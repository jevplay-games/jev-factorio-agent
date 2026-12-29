"""Bounded, read-only disk attribution and growth measurements; never deletes.

Roots are explicitly named by the operator, not inferred from historical paths.
Symlinks, filesystem crossings and duplicate hardlinks are not traversed/counted.
A partial scan cannot establish a growth rate.
"""
from __future__ import annotations

import argparse
import errno
import json
import math
import os
import stat
import sys
import time
from contextlib import ExitStack, contextmanager
from itertools import dropwhile
from pathlib import Path

from .operational_safety import _unique_json_object, atomic_json, storage_sample


_STAT_BLOCK_BYTES = 512
# Linux stat exposes st_size and st_blocks as at most signed 64-bit values.
_MAX_FILE_STAT = (1 << 63) - 1
# Linux encodes device IDs in 32 bits even when st_dev is wider.
_MAX_STAT_DEVICE = 0xffffffff if sys.platform == "linux" else (1 << 64) - 1


def _raise_descriptor_exhaustion(error: OSError) -> None:
    if error.errno in (errno.EMFILE, errno.ENFILE):
        raise OSError(error.errno, "Storage audit file descriptor exhaustion; "
                      "close open files or increase the process or system descriptor limit") from error


def _check_overlap(paths: list[Path]) -> None:
    if any(a == b or a in b.parents or b in a.parents
           for i, a in enumerate(paths) for b in paths[i + 1:]):
        raise ValueError("Overlapping inventory roots would double count growth")


def _verify_root(path: Path, resolved: Path, info: os.stat_result, fd: int | None = None) -> None:
    message = f"Inventory root identity could not be verified for {path}"
    try:
        if not (os.path.samestat(info, path.lstat())
                and os.path.samestat(info, resolved.lstat())
                and (fd is None or os.path.samestat(info, os.fstat(fd)))):
            raise ValueError(message)
    except OSError as error:
        _raise_descriptor_exhaustion(error)
        raise ValueError(message) from error


@contextmanager
def _open_root(path: Path, resolved: Path, info: os.stat_result):
    fd = None
    with ExitStack() as handles:
        if sys.platform == "linux":
            flags = os.O_DIRECTORY | os.O_NOFOLLOW
            try:
                fd = os.open(path, os.O_RDONLY | flags)
            except OSError as error:
                _raise_descriptor_exhaustion(error)
                # Keep filesystem sampling tied to the root even when opening
                # it for reading fails. Listing an O_PATH handle is a scan error.
                try:
                    fd = os.open(path, os.O_PATH | flags)
                except OSError as error:
                    _raise_descriptor_exhaustion(error)
                    _verify_root(path, resolved, info)
                    raise
            handles.callback(os.close, fd)
        _verify_root(path, resolved, info, fd)
        yield path if fd is None else fd
        _verify_root(path, resolved, info)


@contextmanager
def _scan_directory(source: int | Path, directory: Path, expected: os.stat_result):
    with ExitStack() as handles:
        if isinstance(source, int):
            target = source
            if directory != Path("."):
                target = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                 dir_fd=source)
                handles.callback(os.close, target)
            current = os.fstat(target)
        else:
            current = directory.lstat()
            target = directory
        if not stat.S_ISDIR(current.st_mode) or not os.path.samestat(current, expected):
            raise OSError("Inventory directory changed during scan")
        yield handles.enter_context(os.scandir(target))


def _scan_roots(roots, remaining, seconds, clock):
    seen = {}
    rows = {}
    shared = {name: set() for name in roots}
    started = None
    for name, (path, resolved, root_info) in sorted(roots.items()):
        device = root_info.st_dev
        row = {"path": str(path), "resolved_path": str(resolved),
               "device": device, "allocated_bytes": 0,
               "logical_bytes": 0, "entries": 0, "complete": True,
               "errors": 0, "cross_filesystem_skips": 0}
        with _open_root(path, resolved, root_info) as source:
            if started is None:
                started = clock()
            pending = [(Path(".") if isinstance(source, int) else path, root_info)]
            while pending:
                if remaining <= 0 or clock() - started >= seconds:
                    row["complete"] = False
                    break
                directory, expected = pending.pop()
                try:
                    with _scan_directory(source, directory, expected) as entries:
                        for entry in entries:
                            if remaining <= 0 or clock() - started >= seconds:
                                row["complete"] = False
                                break
                            remaining -= 1
                            row["entries"] += 1
                            try:
                                info = entry.stat(follow_symlinks=False)
                                if info.st_dev != device:
                                    row["cross_filesystem_skips"] += 1
                                    continue
                                identity = info.st_dev, info.st_ino
                                if identity in seen:
                                    owner = seen[identity]
                                    if stat.S_ISREG(info.st_mode) and owner != name:
                                        shared[owner].add(name)
                                        shared[name].add(owner)
                                    continue
                                seen[identity] = name
                                if stat.S_ISREG(info.st_mode):
                                    row["logical_bytes"] += info.st_size
                                    row["allocated_bytes"] += (
                                        getattr(info, "st_blocks", 0) * _STAT_BLOCK_BYTES
                                    )
                                elif stat.S_ISDIR(info.st_mode):
                                    pending.append((directory / entry.name, info))
                            except OSError as error:
                                _raise_descriptor_exhaustion(error)
                                row["errors"] += 1
                                row["complete"] = False
                except OSError as error:
                    _raise_descriptor_exhaustion(error)
                    row["errors"] += 1
                    row["complete"] = False
            row["filesystem"] = storage_sample(source)
        rows[name] = row
    for name, row in rows.items():
        row["shared_roots"] = sorted(shared[name])
    return rows, started


def snapshot(roots: dict[str, Path], *, maximum_entries: int = 200000,
             seconds: float = 15, clock=time.monotonic) -> dict:
    if not roots or maximum_entries < 1 or not 0 < seconds <= 3600:
        raise ValueError("Positive bounded scan parameters and named roots required")
    selected = {}
    for name, supplied in roots.items():
        path = Path(supplied).absolute()
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError) as error:
            raise ValueError("Inventory roots must be existing, non-symlink directories") from error
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("Inventory roots must be existing, non-symlink directories")
        resolved = path.resolve()
        _verify_root(path, resolved, info)
        selected[name] = path, resolved, info
    _check_overlap([resolved for _, resolved, _ in selected.values()])
    rows, started = _scan_roots(selected, maximum_entries, seconds, clock)
    cpu = {}
    for name, file in (("cpu_pressure", "/proc/pressure/cpu"), ("load_average", "/proc/loadavg")):
        try:
            cpu[name] = Path(file).read_text()[:1024].strip()
        except OSError:
            cpu[name] = None
    at = time.time()
    scan_seconds = clock() - started
    for path, resolved, info in selected.values():
        _verify_root(path, resolved, info)
    return {"schema": 1, "at": at, "scan_seconds": scan_seconds,
            "complete": all(row["complete"] for row in rows.values()),
            "roots": rows, "cpu": cpu}


def _inventory_path(value: object) -> Path:
    if not isinstance(value, str) or "\0" in value or not Path(value).is_absolute():
        raise ValueError("Malformed inventory root path")
    return Path(value)


def _overlaps_named_root(path: Path, roots: set[Path]) -> bool:
    # A named directory cannot be a symlink, so direct children overlap.
    if path.name != "..":
        return path.parent != path and path.parent in roots
    # Each trailing .. selects an ancestor of the preceding directory.
    # Stop at the first ordinary component, which could be an intermediate link.
    if os.name == "posix":
        while path.name == "..":
            path = path.parent
            if path in roots:
                return True
    return False


def _reduce_known_parents(path: Path, directories: set[Path]) -> Path:
    """Collapse .. only when its preceding component is a known directory."""
    if os.name != "posix":
        return path
    parts = [path.anchor]
    for part in path.parts[1:]:
        # A named root can end in .., but two upward steps never cancel.
        if part == ".." and parts[-1] != ".." and Path(*parts) in directories:
            if len(parts) > 1:
                parts.pop()
        else:
            parts.append(part)
    return Path(*parts)


def _validate_destinations(paths: list[Path], targets: list[Path], canonical: set[Path]) -> None:
    """Propagate scan-time destinations without consulting the current filesystem."""
    known = {path: path for path in canonical}
    facts = list(zip(paths, targets))
    # A non-link leaf fixes its parent's destination, even through a link.
    facts.extend((path.parent, target.parent) for path, target in zip(paths, targets)
                 if path.name not in ("", ".."))

    # A shorter alias can expose a new spelling of a longer one. Revisit
    # paths until all such prefixes are known, independent of row order.
    while True:
        previous_size = len(known)
        for path, target in facts:
            prefix = Path(path.anchor)
            for part in path.parts[1:]:
                prefix = known.get(prefix, prefix)
                if part == ".." and prefix in canonical:
                    prefix = prefix.parent
                else:
                    prefix = prefix / part
            if known.setdefault(prefix, target) != target:
                raise ValueError("Conflicting resolved inventory root paths")
        if len(known) == previous_size:
            return


def _validate_totals(row: dict, name: str, peers: set[str]) -> None:
    blocks, remainder = divmod(row["allocated_bytes"], _STAT_BLOCK_BYTES)
    if remainder:
        raise ValueError("Invalid root allocated_bytes: expected 512-byte blocks")
    unskipped = row["entries"] - row["cross_filesystem_skips"]
    if unskipped < 0:
        raise ValueError("Filesystem skips cannot exceed entries")

    # Each earlier owner accounts for at least one duplicate entry. One file
    # owned by this root can account for any number of later peers.
    available = unskipped - sum(peer < name for peer in peers)
    owns_shared_file = any(peer > name for peer in peers)
    if available < int(owns_shared_file):
        raise ValueError("Invalid root shared_roots: too few inventory entries")

    # At most one error belongs to the root itself. Every other error
    # uses an entry that could not have contributed regular-file bytes.
    minimum_files = int(bool(blocks or row["logical_bytes"] or owns_shared_file))
    if row["errors"] > 1 + available - minimum_files:
        raise ValueError("Too many scan errors for inventory entries")
    possible_files = available - max(0, row["errors"] - 1)
    max_stat_total = possible_files * _MAX_FILE_STAT
    if blocks > max_stat_total:
        raise ValueError("Invalid root allocated_bytes: exceeds possible file block counts")
    if row["logical_bytes"] > max_stat_total:
        raise ValueError("Invalid root logical_bytes: exceeds possible file sizes")
    if row["complete"] and row["errors"]:
        raise ValueError("A scan with errors cannot be complete")


def _is_finite_number(value: object) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _validate_sample(sample: dict) -> None:
    """Reject malformed evidence before comparing any roots."""
    if not isinstance(sample, dict) or type(sample.get("schema")) is not int or sample["schema"] != 1:
        raise ValueError("Unsupported or malformed snapshot schema")
    roots = sample.get("roots")
    if (not _is_finite_number(sample.get("at")) or type(sample.get("complete")) is not bool
            or not isinstance(roots, dict) or not roots):
        raise ValueError("Malformed snapshot")
    scan_seconds = sample.get("scan_seconds")
    if not _is_finite_number(scan_seconds) or scan_seconds < 0:
        raise ValueError("Invalid snapshot scan_seconds: expected a finite nonnegative number")
    seen_paths = set()
    supplied = []
    resolved = []
    sharing: dict[str, set[str]] = {}
    for name, row in roots.items():
        if (not isinstance(name, str) or not name or not isinstance(row, dict)
                or type(row.get("complete")) is not bool):
            raise ValueError("Malformed inventory root")
        path = _inventory_path(row.get("path"))
        # Linux treats // as /. At the root, .. stays at the root.
        # Keep later .. components because they may follow a symlink.
        if path.anchor == "/" or (sys.platform == "linux" and path.anchor == "//"):
            path = Path("/", *dropwhile(lambda part: part == "..", path.parts[1:]))
        if os.name == "posix" and path == Path("/") and len(roots) > 1:
            raise ValueError("Overlapping inventory root paths")
        if path in seen_paths:
            raise ValueError("Duplicate inventory root path")
        seen_paths.add(path)
        supplied.append(path)
        if "resolved_path" in row:
            target = _inventory_path(row["resolved_path"])
            if ".." in target.parts or (sys.platform == "linux" and row["resolved_path"].startswith("//")):
                raise ValueError("Malformed resolved inventory root path")
            # Only intermediate components can be links. A final .. is
            # special because it selects the parent after link resolution.
            if os.name == "posix" and path.name != ".." and target.name != path.name:
                raise ValueError("Invalid resolved inventory root path")
            resolved.append(target)
        for field in ("device", "allocated_bytes", "logical_bytes", "entries",
                      "errors", "cross_filesystem_skips"):
            value = row.get(field)
            if type(value) is not int or value < 0:
                raise ValueError(f"Invalid root {field}")
        if row["device"] > _MAX_STAT_DEVICE:
            raise ValueError("Invalid root device: exceeds the stat device range")
        if "shared_roots" in row:
            peers = row["shared_roots"]
            if (not isinstance(peers, list)
                    or any(not isinstance(peer, str) or peer == name or peer not in roots
                           for peer in peers)
                    or len(peers) != len(set(peers))):
                raise ValueError("Invalid root shared_roots")
            sharing[name] = set(peers)

    # Historical rows can omit sharing metadata. A recorded link still
    # constrains both roots, and two recorded lists must agree.
    known_sharing = {name: set() for name in roots}
    for name, peers in sharing.items():
        for peer in peers:
            if (roots[name]["device"] != roots[peer]["device"]
                    or (peer in sharing and name not in sharing[peer])):
                raise ValueError("Conflicting shared_roots metadata")
            known_sharing[name].add(peer)
            known_sharing[peer].add(name)
    for name, row in roots.items():
        _validate_totals(row, name, known_sharing[name])

    if any(_overlaps_named_root(path, seen_paths) for path in seen_paths):
        raise ValueError("Overlapping inventory root paths")
    if resolved and len(resolved) != len(roots):
        raise ValueError("Missing resolved inventory root path")
    _check_overlap(resolved)
    # Every ancestor of a resolved target is a real directory. Only
    # intermediate components of supplied paths can still be symlinks.
    targets = set(resolved)
    resolved_parents = {parent for target in targets for parent in target.parents}
    canonical = targets | resolved_parents | {Path("/")}
    directories = seen_paths | canonical
    reduced = [_reduce_known_parents(path, directories) for path in supplied]
    if len(set(reduced)) != len(reduced) or any(
            _overlaps_named_root(path, set(reduced) - {path}) for path in reduced):
        raise ValueError("Overlapping inventory root paths")
    for path, own_target in zip(reduced, resolved):
        other_targets = targets - {own_target}
        if (path in resolved_parents or path in other_targets
                or _overlaps_named_root(path, other_targets)):
            raise ValueError("Overlapping inventory root paths")
        # With a canonical parent, the final non-symlink root must resolve to itself.
        if os.name == "posix" and path.parent in canonical and path != own_target:
            raise ValueError("Invalid resolved inventory root path")
    if os.name == "posix" and resolved:
        _validate_destinations(reduced, resolved, canonical)
    limit_reached = False
    for name in sorted(roots):
        row = roots[name]
        if limit_reached and (row["complete"] or row["entries"] or row["errors"]):
            raise ValueError("Roots after a scan limit must be unscanned")
        if not row["complete"] and not row["errors"]:
            limit_reached = True
    if sample["complete"] != all(row["complete"] for row in roots.values()):
        raise ValueError("Snapshot completeness does not match roots")


def growth(before: dict, after: dict) -> dict:
    _validate_sample(before)
    _validate_sample(after)
    elapsed = after["at"] - before["at"]
    if not _is_finite_number(elapsed) or elapsed <= 0 or set(before["roots"]) != set(after["roots"]):
        raise ValueError("Snapshots must have matching roots and increasing timestamps")

    def unambiguous(report, name):
        current = report["roots"][name]
        peers = [peer for peer_name, peer in report["roots"].items()
                 if peer_name != name and peer["device"] == current["device"]]
        # A partial or historical peer may hide a cross-root link.
        return (not current.get("shared_roots", [])
                and (not peers or ("shared_roots" in current
                     and all(peer["complete"] and "shared_roots" in peer
                             for peer in peers))))

    rows = {}
    for name, row in after["roots"].items():
        old = before["roots"][name]
        comparable = (old["complete"] and row["complete"]
                      and old["path"] == row["path"] and old["device"] == row["device"]
                      and ("resolved_path" not in old or "resolved_path" not in row
                           or old["resolved_path"] == row["resolved_path"])
                      and unambiguous(before, name) and unambiguous(after, name))
        delta = row["allocated_bytes"] - old["allocated_bytes"] if comparable else None
        try:
            rate = delta / elapsed if delta is not None else None
            if rate is not None and not math.isfinite(rate):
                raise ValueError("Nonfinite growth rate")
        except OverflowError as error:
            raise ValueError("Nonfinite growth rate") from error
        rows[name] = {"comparable": comparable, "allocated_delta": delta,
                      "bytes_per_second": rate}
    return {"elapsed_seconds": elapsed, "roots": rows,
            "note": "Changes attribute measured roots, not the initiating application fault."}


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", action="append", required=True, metavar="LABEL=PATH")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--maximum-entries", type=int, default=200000)
    parser.add_argument("--seconds", type=float, default=15)
    args = parser.parse_args()
    roots = {}
    for value in args.root:
        name, path = value.split("=", 1)
        if not name or name in roots:
            parser.error("Each root needs a unique nonempty label")
        roots[name] = Path(path)
    report = snapshot(roots, maximum_entries=args.maximum_entries, seconds=args.seconds)
    if args.previous:
        report["growth"] = growth(json.loads(args.previous.read_text(),
                                             object_pairs_hook=_unique_json_object), report)
    atomic_json(args.output, report)
    print(json.dumps({"complete": report["complete"], "scan_seconds": report["scan_seconds"]}))


if __name__ == "__main__":
    cli()
