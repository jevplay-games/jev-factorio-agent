"""Growth evidence validates snapshots without modifying inventory roots."""
from copy import deepcopy
import errno
import os
from pathlib import Path
import sys

import pytest

from jev_factorio.storage_audit import growth, snapshot


@pytest.fixture
def samples(tmp_path):
    roots = {name: tmp_path / name for name in ("controller", "other")}
    for root in roots.values():
        root.mkdir()
        (root / "data").write_bytes(b'a' * 8192)
    before = snapshot(roots)
    (roots["controller"] / "data").write_bytes(b'b' * 16384)
    after = snapshot(roots)
    after["at"] = before["at"] + 10
    return roots, before, after


def test_normal_and_negative_growth_is_allocated_not_logical(samples):
    roots, before, after = samples
    report = growth(before, after)
    for name in roots:
        old, new = before["roots"][name], after["roots"][name]
        row = report["roots"][name]
        assert row["allocated_delta"] == new["allocated_bytes"] - old["allocated_bytes"]
        assert row["bytes_per_second"] == row["allocated_delta"] / 10
    reverse = deepcopy(after)
    reverse["at"] = after["at"] + 10
    reverse["roots"]["controller"]["allocated_bytes"] = 0
    reverse["roots"]["controller"]["logical_bytes"] = 100000
    assert growth(after, reverse)["roots"]["controller"]["allocated_delta"] < 0
    assert (roots["controller"] / "data").read_bytes() == b'b' * 16384


def test_incomplete_and_changed_identity_are_incomparable(samples):
    _, before, after = samples
    for field, value in (("complete", False), ("device", after["roots"]["controller"]["device"] + 1), ("path", "/different/controller")):
        changed = deepcopy(after)
        changed["roots"]["controller"][field] = value
        if field == "complete":
            changed["complete"] = False
            changed["roots"]["controller"]["errors"] = 1
        row = growth(before, changed)["roots"]["controller"]
        assert row == {"comparable": False, "allocated_delta": None, "bytes_per_second": None}
        assert growth(before, changed)["roots"]["other"]["comparable"] == (field != "complete")


def test_incomplete_root_does_not_hide_growth_on_another_device(samples):
    _, before, after = samples
    for sample in (before, after):
        roots = sample["roots"]
        roots["other"]["device"] = roots["controller"]["device"] + 1
    after["complete"] = False
    after["roots"]["controller"].update(complete=False, errors=1)
    assert growth(before, after)["roots"]["other"]["comparable"]


def test_real_partial_scan_is_incomparable(samples):
    roots, before, after = samples
    partial = snapshot(roots, maximum_entries=1)
    partial["at"] = before["at"] + 5
    assert not partial["complete"]
    assert any(not row["comparable"] for row in growth(before, partial)["roots"].values())


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("device", [
    pytest.param(1 << 32, marks=pytest.mark.skipif(sys.platform != "linux", reason="Linux device encoding")),
    1 << 64,
])
def test_out_of_range_device_on_unscanned_peer_rejected(tmp_path, side, device):
    roots = {name: tmp_path / name for name in ("controller", "other")}
    for path in roots.values():
        path.mkdir()
    source = roots["controller"] / "data"
    source.write_bytes(b'a' * 8192)
    before = snapshot(roots, maximum_entries=1 if side == 0 else 10)
    source.write_bytes(b'b' * 16384)
    after = snapshot(roots, maximum_entries=1 if side == 1 else 10)
    after["at"] = before["at"] + 10

    partial = (before, after)[side]["roots"]
    peer = partial["other"]
    assert partial["controller"]["complete"]
    assert not peer["complete"] and peer["entries"] == 0
    assert peer["device"] == partial["controller"]["device"]
    assert growth(before, after)["roots"]["controller"]["bytes_per_second"] is None

    peer["device"] = device
    with pytest.raises(ValueError, match="device"):
        growth(before, after)


def test_largest_stat_device_is_valid(samples):
    _, before, after = samples
    for sample in (before, after):
        for row in sample["roots"].values():
            row["device"] = 0xffffffff if sys.platform == "linux" else (1 << 64) - 1
    assert growth(before, after)["roots"]["controller"]["comparable"]


@pytest.mark.parametrize("field,value", [
    ("schema", True), ("schema", 2), ("at", True), ("at", float('nan')),
    ("at", float('inf')), ("complete", 1), ("roots", []), ("roots", {}),
])
def test_invalid_snapshot_rejected(samples, field, value):
    _, before, after = samples
    after[field] = value
    with pytest.raises(ValueError):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("duration", [
    -1, True, "1.0", None, float("nan"), float("inf"), float("-inf"),
    pytest.param(10 ** 400, id="overflowing-int"),
])
def test_invalid_scan_duration_rejected(samples, side, duration):
    _, before, after = samples
    (before, after)[side]["scan_seconds"] = duration
    with pytest.raises(ValueError, match="scan_seconds"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
def test_missing_scan_duration_rejected(samples, side):
    _, before, after = samples
    del (before, after)[side]["scan_seconds"]
    with pytest.raises(ValueError, match="scan_seconds"):
        growth(before, after)


def test_nonnegative_scan_durations_are_valid(samples):
    _, before, after = samples
    before["scan_seconds"] = 0
    after["scan_seconds"] = 3600.5
    assert growth(before, after)["elapsed_seconds"] == 10


@pytest.mark.parametrize("field,value", [
    ("complete", "yes"), ("complete", 1), ("errors", True), ("errors", -1),
    ("errors", 1), ("entries", False), ("cross_filesystem_skips", -1),
    ("device", True), ("device", -1), ("path", ""), ("path", None),
    ("allocated_bytes", True), ("allocated_bytes", -1), ("allocated_bytes", 1.5),
    ("logical_bytes", False), ("logical_bytes", -1), ("logical_bytes", float('nan')),
])
def test_invalid_row_rejected(samples, field, value):
    _, before, after = samples
    after["roots"]["controller"][field] = value
    with pytest.raises(ValueError):
        growth(before, after)


def test_bad_shapes_and_times_rejected(samples):
    _, before, after = samples
    cases = [None, [], {}, {**after, "roots": {"controller": None}},
             {**after, "at": before["at"]}, {**after, "at": before["at"] - 1},
             {**after, "roots": {"controller": after["roots"]["controller"]}}]
    for invalid in cases:
        with pytest.raises(ValueError):
            growth(before, invalid)
    first, second = deepcopy(before), deepcopy(after)
    first["at"], second["at"] = -1e308, 1e308
    with pytest.raises(ValueError):
        growth(first, second)


def test_incomplete_scan_with_errors_is_valid_but_incomparable(samples):
    _, before, after = samples
    before["complete"] = False
    before["roots"]["controller"]["complete"] = False
    before["roots"]["controller"]["errors"] = 1
    assert growth(before, after)["roots"]["controller"]["allocated_delta"] is None


def test_missing_fields_and_both_inputs_are_validated(samples):
    _, before, after = samples
    for side in (0, 1):
        for field in ("path", "device", "complete", "errors", "allocated_bytes", "logical_bytes"):
            pair = [deepcopy(before), deepcopy(after)]
            del pair[side]["roots"]["controller"][field]
            with pytest.raises(ValueError):
                growth(*pair)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("allocated", [1, 511, 513])
def test_non_block_aligned_allocated_bytes_rejected(samples, side, allocated):
    _, before, after = samples
    pair = [before, after]
    pair[side]["roots"]["controller"]["allocated_bytes"] = allocated
    with pytest.raises(ValueError, match="allocated_bytes"):
        growth(*pair)


def test_rate_overflow_is_rejected(samples):
    _, before, after = samples
    before["at"], after["at"] = 0, 1e-320
    after["roots"]["controller"]["allocated_bytes"] = (
        before["roots"]["controller"]["allocated_bytes"] + 512
    )
    with pytest.raises(ValueError, match="Nonfinite growth rate"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("field,unit", [("allocated_bytes", 512), ("logical_bytes", 1)])
@pytest.mark.parametrize("entries,skips,errors,possible_files", [
    (1, 0, 0, 1), (3, 1, 0, 2), (4, 1, 2, 2),
])
def test_byte_totals_are_bounded_by_possible_files(
        samples, side, field, unit, entries, skips, errors, possible_files):
    _, before, after = samples
    sample = (before, after)[side]
    row = sample["roots"]["controller"]
    row.update(entries=entries, cross_filesystem_skips=skips, errors=errors,
               complete=not errors)
    sample["complete"] = not errors
    row[field] = ((1 << 63) - 1) * unit * possible_files
    growth(before, after)

    row[field] += unit
    with pytest.raises(ValueError, match=field):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("field,unit", [("allocated_bytes", 512), ("logical_bytes", 1)])
def test_cross_root_hardlink_cannot_contribute_bytes_again(samples, side, field, unit):
    paths, _, _ = samples
    (paths["other"] / "alias").hardlink_to(paths["controller"] / "data")
    before, after = snapshot(paths), snapshot(paths)
    after["at"] = before["at"] + 10
    row = (before, after)[side]["roots"]["other"]
    assert row["shared_roots"] == ["controller"]
    row[field] = ((1 << 63) - 1) * unit
    assert growth(before, after)["roots"]["other"]["allocated_delta"] is None

    row[field] += unit
    with pytest.raises(ValueError, match=field):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("shared", [False, [None], ["missing"], ["controller"],
                                   ["other", "other"], ["other"]])
def test_invalid_shared_root_metadata_rejected(samples, side, shared):
    _, before, after = samples
    (before, after)[side]["roots"]["controller"]["shared_roots"] = shared
    with pytest.raises(ValueError, match="shared_roots"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
def test_roots_on_different_devices_cannot_share_files(samples, side):
    _, before, after = samples
    roots = (before, after)[side]["roots"]
    roots["controller"]["shared_roots"] = ["other"]
    roots["other"].update(shared_roots=["controller"], device=roots["controller"]["device"] + 1)
    with pytest.raises(ValueError, match="shared_roots"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("empty_root", ["controller", "other"])
def test_sharing_requires_entries_in_both_roots(samples, side, empty_root):
    _, before, after = samples
    roots = (before, after)[side]["roots"]
    roots["controller"]["shared_roots"] = ["other"]
    roots["other"]["shared_roots"] = ["controller"]
    roots[empty_root].update(entries=0, allocated_bytes=0, logical_bytes=0)
    with pytest.raises(ValueError, match="shared_roots"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("entries,skips,allocated,logical", [
    (0, 1, 0, 0), (1, 2, 0, 0),
    (0, 0, 4096, 0), (0, 0, 0, 1),
    (2, 2, 4096, 0), (2, 2, 0, 1),
])
def test_impossible_entry_and_byte_counts_rejected(tmp_path, side, entries, skips, allocated, logical):
    root = tmp_path / "empty"
    root.mkdir()
    before = snapshot({"root": root})
    after = deepcopy(before)
    after["at"] = before["at"] + 10
    pair = [before, after]
    pair[side]["roots"]["root"].update(
        entries=entries, cross_filesystem_skips=skips,
        allocated_bytes=allocated, logical_bytes=logical,
    )
    with pytest.raises(ValueError):
        growth(*pair)


def test_empty_roots_remain_comparable(tmp_path):
    before = snapshot({"root": tmp_path})
    after = deepcopy(before)
    after["at"] = before["at"] + 10
    assert growth(before, after)["roots"]["root"] == {
        "comparable": True, "allocated_delta": 0, "bytes_per_second": 0,
    }


def test_all_skipped_entries_without_bytes_are_valid(tmp_path):
    before = snapshot({"root": tmp_path})
    after = deepcopy(before)
    after["at"] = before["at"] + 10
    after["roots"]["root"].update(entries=2, cross_filesystem_skips=2)
    assert growth(before, after)["roots"]["root"]["allocated_delta"] == 0


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("entries,skips,allocated,logical,max_errors", [
    (0, 0, 0, 0, 1),
    (2, 2, 0, 0, 1),
    (3, 1, 0, 0, 3),
    (3, 1, 512, 0, 2),
    (3, 1, 0, 1, 2),
])
def test_scan_error_limit(samples, side, entries, skips, allocated, logical, max_errors):
    _, before, after = samples
    sample = (before, after)[side]
    sample["complete"] = False
    row = sample["roots"]["controller"]
    row.update(complete=False, entries=entries, cross_filesystem_skips=skips,
               allocated_bytes=allocated, logical_bytes=logical, errors=max_errors)
    roots = growth(before, after)["roots"]
    assert not roots["controller"]["comparable"]
    assert not roots["other"]["comparable"]

    row["errors"] += 1
    with pytest.raises(ValueError, match="errors"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
def test_duplicate_root_paths_rejected(samples, side):
    _, before, after = samples
    roots = (before, after)[side]["roots"]
    roots["other"]["path"] = roots["controller"]["path"]
    with pytest.raises(ValueError, match="Duplicate"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("paths", [('/data', '/data/logs'), ('/data/logs', '/data')])
def test_overlapping_root_paths_rejected(samples, side, paths):
    _, before, after = samples
    roots = (before, after)[side]["roots"]
    roots["controller"]["path"], roots["other"]["path"] = paths
    for row in roots.values():
        row["resolved_path"] = "/data" if row["path"] == "/data" else "/archive/logs"
    with pytest.raises(ValueError, match="[Oo]verlap"):
        growth(before, after)


def test_sibling_root_paths_remain_comparable(samples):
    _, before, after = samples
    for sample in (before, after):
        sample["roots"]["controller"].update(path="/data/logs", resolved_path="/data/logs")
        sample["roots"]["other"].update(path="/data/logs-archive", resolved_path="/data/logs-archive")
    assert all(row["comparable"] for row in growth(before, after)["roots"].values())


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("parent", ["/current", "/../current", "/current/data/.."])
def test_conflicting_sibling_parent_targets_rejected(samples, side, parent):
    _, before, after = samples
    for sample in (before, after):
        sample["roots"]["controller"].update(path="/current/data", resolved_path="/new/data")
        sample["roots"]["other"].update(path=parent + "/logs", resolved_path="/new/logs")
    (before, after)[side]["roots"]["controller"]["resolved_path"] = "/old/data"
    with pytest.raises(ValueError, match="resolved"):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
def test_siblings_under_shared_symlink(tmp_path):
    link = tmp_path / "current"
    roots = {name: link / name for name in ("data", "logs")}
    for target in ("old", "new"):
        for name in roots:
            (tmp_path / target / name).mkdir(parents=True)
    link.symlink_to(tmp_path / "old", target_is_directory=True)
    before = snapshot(roots)
    after = snapshot(roots)
    after["at"] = before["at"] + 1
    assert all(row["comparable"] for row in growth(before, after)["roots"].values())

    link.unlink()
    link.symlink_to(tmp_path / "new", target_is_directory=True)
    changed = snapshot(roots)
    changed["at"] = after["at"] + 1
    assert all(not row["comparable"] for row in growth(after, changed)["roots"].values())


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("changes", [
    {"complete": True},
    {"complete": False, "entries": 1},
    {"complete": False, "errors": 1},
])
def test_roots_after_limit_must_be_unscanned(samples, side, changes):
    _, before, after = samples
    sample = (before, after)[side]
    sample["complete"] = False
    sample["roots"]["controller"]["complete"] = False
    later = sample["roots"]["other"]
    later.update(complete=False, entries=0, errors=0, allocated_bytes=0,
                 logical_bytes=0, cross_filesystem_skips=0)
    later.update(changes)
    # Insertion order is not necessarily scan order in edited JSON.
    sample["roots"] = dict(reversed(list(sample["roots"].items())))
    with pytest.raises(ValueError, match="limit"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
def test_unscanned_roots_after_limit_are_valid(samples, side):
    _, before, after = samples
    sample = (before, after)[side]
    sample["complete"] = False
    sample["roots"]["controller"]["complete"] = False
    sample["roots"]["other"].update(complete=False, entries=0, errors=0,
                                     allocated_bytes=0, logical_bytes=0,
                                     cross_filesystem_skips=0)
    assert not growth(before, after)["roots"]["other"]["comparable"]


def test_intermediate_symlink_preserves_disjoint_roots(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    archive = tmp_path / "archive"
    (archive / "logs").mkdir(parents=True)
    link = data / "link"
    link.symlink_to(archive, target_is_directory=True)
    roots = {"data": data, "logs": link / "logs"}
    before = snapshot(roots)
    after = snapshot(roots)
    after["at"] = before["at"] + 1
    link.unlink()
    (link / "logs").mkdir(parents=True)
    assert all(row["comparable"] for row in growth(before, after)["roots"].values())
    logs = before["roots"]["logs"]
    assert logs["path"] == str(link / "logs")
    assert logs["resolved_path"] == str((archive / "logs").resolve())

    for sample in (before, after):
        for row in sample["roots"].values():
            del row["resolved_path"]
        assert growth(before, after)["roots"]["logs"]["comparable"]


def test_changed_symlink_target_is_incomparable(tmp_path):
    link = tmp_path / "link"
    for name in ("first", "second"):
        (tmp_path / name / "logs").mkdir(parents=True)
    roots = {"logs": link / "logs"}
    link.symlink_to(tmp_path / "first", target_is_directory=True)
    before = snapshot(roots)
    link.unlink()
    link.symlink_to(tmp_path / "second", target_is_directory=True)
    after = snapshot(roots)
    after["at"] = before["at"] + 1
    assert not growth(before, after)["roots"]["logs"]["comparable"]


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("field", ["path", "resolved_path"])
@pytest.mark.parametrize("value", ["logs", "/data/\0logs"])
def test_invalid_inventory_paths_rejected(samples, side, field, value):
    _, before, after = samples
    (before, after)[side]["roots"]["controller"][field] = value
    with pytest.raises(ValueError):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("suffix", ["", "/nested/logs"])
def test_resolved_overlap_rejected(samples, side, suffix):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    rows["controller"].update(path="/first/archive", resolved_path="/archive")
    rows["other"].update(path="/second/archive" + suffix, resolved_path="/archive" + suffix)
    with pytest.raises(ValueError, match="Overlapping"):
        growth(before, after)


def test_partial_resolved_paths_rejected(samples):
    _, before, after = samples
    del before["roots"]["other"]["resolved_path"]
    with pytest.raises(ValueError, match="Missing resolved"):
        growth(before, after)


@pytest.mark.parametrize("value", [None, "/archive/../logs"])
def test_malformed_resolved_path_rejected(samples, value):
    _, before, after = samples
    before["roots"]["other"]["resolved_path"] = value
    with pytest.raises(ValueError):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX root semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("root_label", ["controller", "other"])
@pytest.mark.parametrize("legacy", [False, True])
def test_posix_root_overlaps_every_other_supplied_path(samples, side, root_label, legacy):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    other_label = "other" if root_label == "controller" else "controller"
    rows[root_label]["path"] = "/"
    rows[other_label]["path"] = "/data/deep/logs"
    if legacy:
        for row in rows.values():
            del row["resolved_path"]
    else:
        rows[root_label]["resolved_path"] = "/different"
        rows[other_label]["resolved_path"] = "/elsewhere/logs"
    with pytest.raises(ValueError, match="[Oo]verlap"):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX root semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("path,target", [
    ("/", "/"), ("/data", "/data"), ("/..", "/"), ("/../../data", "/data"),
])
def test_posix_root_must_resolve_to_itself(samples, side, path, target):
    _, before, after = samples
    for sample in (before, after):
        del sample["roots"]["other"]
        sample["roots"]["controller"].update(path=path, resolved_path=target)
    assert growth(before, after)["roots"]["controller"]["comparable"]
    (before, after)[side]["roots"]["controller"]["resolved_path"] = "/elsewhere" + target
    with pytest.raises(ValueError, match="resolved"):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX root semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("path,target", [
    ("/..", "/archive"),
    ("/../data", "/archive/data"),
    ("/../../data/logs", "/archive/logs"),
])
def test_leading_parents_cannot_hide_overlapping_roots(samples, side, legacy, path, target):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    rows["controller"].update(path="/data", resolved_path="/data")
    rows["other"].update(path=path, resolved_path=target)
    if legacy:
        for row in rows.values():
            del row["resolved_path"]
    with pytest.raises(ValueError, match="Duplicate|Overlapping"):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX parent semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("paths", [
    ("/data", "/data/.."),
    ("/../site/data/../..", "/site/data"),
])
def test_named_root_overlaps_its_parents(samples, side, legacy, paths):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    for label, path in zip(("controller", "other"), paths):
        row = rows[label]
        row["path"] = path
        if legacy:
            del row["resolved_path"]
        else:
            row["resolved_path"] = "/archive" if path.endswith("/..") else path
    with pytest.raises(ValueError, match="Overlapping"):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX parent semantics")
@pytest.mark.parametrize("reverse", [False, True])
def test_consecutive_parents_after_named_root(tmp_path, monkeypatch, reverse):
    monkeypatch.chdir(tmp_path)
    nested = Path("base/nested")
    nested.mkdir(parents=True)
    Path("logs").mkdir()
    base, logs = ("b", "a") if reverse else ("a", "b")
    roots = {base: nested / "..", logs: nested / ".." / ".." / "logs"}
    before = snapshot(roots)
    after = snapshot(roots)
    after["at"] = before["at"] + 1
    assert before["roots"][base]["resolved_path"] == str(tmp_path.resolve() / "base")
    assert before["roots"][logs]["resolved_path"] == str(tmp_path.resolve() / "logs")
    rows = growth(before, after)["roots"]
    assert rows[base]["comparable"] and rows[logs]["comparable"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
@pytest.mark.parametrize("legacy", [False, True])
def test_parent_after_symlink_uses_scan_time_target(tmp_path, legacy):
    data = tmp_path / "data"
    data.mkdir()
    archive = tmp_path / "archive"
    (archive / "nested").mkdir(parents=True)
    link = data / "link"
    link.symlink_to(archive / "nested", target_is_directory=True)
    roots = {"data": data, "archive": link / ".."}
    before = snapshot(roots)
    after = snapshot(roots)
    after["at"] = before["at"] + 1
    assert before["roots"]["archive"]["resolved_path"] == str(archive.resolve())
    if legacy:
        for sample in (before, after):
            for row in sample["roots"].values():
                del row["resolved_path"]
    assert all(row["comparable"] for row in growth(before, after)["roots"].values())


@pytest.mark.skipif(sys.platform != "linux" or not Path("/proc/self/fd").is_dir(),
                    reason="Linux procfs directory handles")
def test_snapshot_rejects_resolved_replacement_for_proc_fd_parent(tmp_path):
    root = tmp_path / "data"
    child = root / "child"
    child.mkdir(parents=True)
    fd = os.open(child, os.O_RDONLY | os.O_DIRECTORY)
    try:
        selected = Path(f"/proc/self/fd/{fd}") / ".."
        assert snapshot({"data": selected})["roots"]["data"]["resolved_path"] == str(root.resolve())

        child.rmdir()
        root.rmdir()
        root.mkdir()
        (root / "replacement").write_bytes(b"x" * 8192)
        assert not os.path.samestat(selected.stat(), root.stat())

        with pytest.raises(ValueError, match="Inventory root identity"):
            snapshot({"data": selected})
    finally:
        os.close(fd)


def test_snapshot_rejects_root_replaced_during_scan(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    (root / "original").write_text("original")
    calls = 0

    def clock():
        nonlocal calls
        calls += 1
        if calls == 2:
            root.rename(tmp_path / "moved")
            root.mkdir()
            (root / "replacement").write_text("replacement")
        return 0

    with pytest.raises(ValueError, match="Inventory root identity"):
        snapshot({"data": root}, clock=clock)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux directory handles")
def test_snapshot_many_empty_roots_under_descriptor_limit(tmp_path):
    import resource

    roots = {str(index): tmp_path / str(index) for index in range(40)}
    for root in roots.values():
        root.mkdir()
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY and soft < 32:
        pytest.skip("Test needs a soft descriptor limit of at least 32")
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, hard))
    try:
        report = snapshot(roots, maximum_entries=1)
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    assert report["complete"]
    assert set(report["roots"]) == set(roots)
    assert all(row["complete"] and row["entries"] == 0 and row["errors"] == 0
               for row in report["roots"].values())


@pytest.mark.skipif(sys.platform != "linux", reason="Linux directory handles")
@pytest.mark.parametrize("free_slots,nested", [(0, False), (1, False), (2, True)])
def test_snapshot_reports_descriptor_exhaustion(tmp_path, free_slots, nested):
    import resource

    root = tmp_path / "data"
    directory = root / "nested" if nested else root
    directory.mkdir(parents=True)
    (directory / "payload").write_bytes(b"x" * 8192)
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft != resource.RLIM_INFINITY and soft < 32:
        pytest.skip("Test needs a soft descriptor limit of at least 32")
    handles = []
    failure = None
    resource.setrlimit(resource.RLIMIT_NOFILE, (32, hard))
    try:
        while True:
            try:
                handles.append(os.open(os.devnull, os.O_RDONLY))
            except OSError as error:
                if error.errno != errno.EMFILE:
                    raise
                break
        for _ in range(free_slots):
            os.close(handles.pop())
        try:
            snapshot({"data": root})
        except OSError as error:
            failure = error
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
        for handle in handles:
            os.close(handle)
    assert failure is not None
    assert failure.errno == errno.EMFILE
    assert "file descriptor" in str(failure).lower()
    assert "increase" in str(failure).lower()


@pytest.mark.parametrize("error_number", [errno.EMFILE, errno.ENFILE])
def test_snapshot_reports_scandir_descriptor_exhaustion(tmp_path, monkeypatch, error_number):
    from jev_factorio import storage_audit

    def exhausted(*args):
        raise OSError(error_number, "exhausted")

    monkeypatch.setattr(storage_audit.os, "scandir", exhausted)
    with pytest.raises(OSError, match="file descriptor.*increase") as caught:
        snapshot({"data": tmp_path})
    assert caught.value.errno == error_number


@pytest.mark.skipif(sys.platform != "linux", reason="Linux directory permissions")
@pytest.mark.parametrize("mode, populated, entries, errors", [
    pytest.param(0o400, False, 0, 0, id="readable-empty"),
    pytest.param(0o400, True, 1, 1, id="readable-with-inaccessible-entry"),
    pytest.param(0o000, False, 0, 1, id="unreadable"),
])
def test_snapshot_root_listing_permissions(tmp_path, mode, populated, entries, errors):
    limited = tmp_path / "limited"
    limited.mkdir()
    if populated:
        (limited / "payload").write_text("payload")
    data = tmp_path / "data"
    data.mkdir()
    payload = data / "payload"
    payload.write_bytes(b"a" * 8192)
    roots = {"limited": limited, "data": data}

    limited.chmod(mode)
    try:
        if os.access(limited, os.X_OK) or (mode == 0 and os.access(limited, os.R_OK)):
            pytest.skip("Test requires enforcement of directory permission bits")
        before = snapshot(roots)
        payload.write_bytes(b"b" * 16384)
        after = snapshot(roots)
    finally:
        limited.chmod(0o700)
    after["at"] = before["at"] + 1
    for report in (before, after):
        row = report["roots"]["limited"]
        assert row["entries"] == entries
        assert row["errors"] == errors
        assert row["complete"] == (errors == 0)
        assert row["device"] == report["roots"]["data"]["device"]
    result = growth(before, after)["roots"]["data"]
    assert result["comparable"] == (errors == 0)
    if errors == 0:
        assert result["bytes_per_second"] == (
            after["roots"]["data"]["allocated_bytes"] - before["roots"]["data"]["allocated_bytes"]
        )


@pytest.mark.skipif(sys.platform != "linux", reason="Linux directory handles")
def test_snapshot_scans_open_root_during_temporary_replacement(tmp_path, monkeypatch):
    from jev_factorio import storage_audit

    root = tmp_path / "data"
    moved = tmp_path / "moved"
    replacement = tmp_path / "replacement"
    for path, payload in ((root, "original"), (replacement, "replacement")):
        (path / "nested").mkdir(parents=True)
        (path / "nested" / "payload").write_text(payload)
    selected = root.stat()
    real_storage_sample = storage_audit.storage_sample
    replaced = False

    def clock():
        nonlocal replaced
        if not replaced:
            # Replace the path after the snapshot has selected its directory.
            root.rename(moved)
            replacement.rename(root)
            replaced = True
        return 0

    def sample_filesystem(source):
        observed = os.fstat(source) if isinstance(source, int) else source.stat()
        assert os.path.samestat(observed, selected)
        sample = real_storage_sample(source)
        root.rename(replacement)
        moved.rename(root)
        return sample

    monkeypatch.setattr(storage_audit, "storage_sample", sample_filesystem)
    row = snapshot({"data": root}, clock=clock)["roots"]["data"]
    assert replaced and row["complete"]
    assert row["logical_bytes"] == len("original")


@pytest.mark.skipif(os.name != "posix", reason="POSIX path semantics")
@pytest.mark.parametrize("side", [0, 1])
def test_intermediate_link_cannot_change_leaf(samples, side):
    _, before, after = samples
    (before, after)[side]["roots"]["controller"].update(
        path="/link/logs", resolved_path="/archive/data")
    with pytest.raises(ValueError, match="resolved"):
        growth(before, after)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux treats // as /")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("paths", [
    ("/first/data", "//first/data"),
    ("//first/data", "/first/data/logs"),
    ("/first/data/logs", "//first/data"),
    ("//", "/first/data/logs"),
    ("/first/data", "//../../first/data"),
])
def test_linux_supplied_path_aliases_rejected(samples, side, legacy, paths):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    rows["controller"].update(path=paths[0], resolved_path="/archive/" + paths[0].split("/")[-1])
    rows["other"].update(path=paths[1], resolved_path="/backup/" + paths[1].split("/")[-1])
    if legacy:
        for row in rows.values():
            del row["resolved_path"]
    with pytest.raises(ValueError, match="Duplicate|Overlapping"):
        growth(before, after)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux resolves // to /")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("suffix", ["", "/nested/logs"])
def test_linux_double_slash_resolved_path_rejected(samples, side, suffix):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    rows["controller"].update(path="/first/data", resolved_path="/data")
    rows["other"].update(path="/second/data" + suffix, resolved_path="//data" + suffix)
    with pytest.raises(ValueError, match="resolved"):
        growth(before, after)


@pytest.mark.skipif(sys.platform != "linux", reason="Linux resolves // to /")
def test_linux_double_slash_supplied_path_is_valid(samples):
    _, before, after = samples
    for sample in (before, after):
        sample["roots"]["controller"].update(path="//data", resolved_path="/data")
    assert growth(before, after)["roots"]["controller"]["comparable"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX parent semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_named_directory_parent_then_return_rejected(samples, side, legacy, reverse):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    values = [("/data", "/data"), ("/data/../data", "/archive/data")]
    if reverse:
        values.reverse()
    for row, (path, target) in zip(rows.values(), values):
        row.update(path=path, resolved_path=target)
        if legacy:
            del row["resolved_path"]
    with pytest.raises(ValueError, match="Duplicate|Overlapping"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("reverse", [False, True])
def test_supplied_path_cannot_be_direct_child_of_other_target(samples, side, reverse):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    values = [("/alias/data", "/data"), ("/data/logs", "/archive/logs")]
    if reverse:
        values.reverse()
    for row, (path, target) in zip(rows.values(), values):
        row.update(path=path, resolved_path=target)
    with pytest.raises(ValueError, match="Overlapping"):
        growth(before, after)


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("nested,step_back", [("", False), ("one/two", False), ("one/two", True)])
def test_resolved_target_cannot_be_under_another_supplied_root(tmp_path, side, reverse, nested, step_back):
    data = tmp_path.resolve() / "srv" / "data"
    archive = tmp_path / "archive" / "data"
    archive.mkdir(parents=True)
    (data / nested / "logs").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.symlink_to(data / nested, target_is_directory=True)
    data_label, logs_label = ("b", "a") if reverse else ("a", "b")
    roots = {data_label: archive, logs_label: alias / "logs"}
    before = snapshot(roots)
    after = snapshot(roots)
    after["at"] = before["at"] + 1
    # Keep the logs identity intact, but claim its ancestor redirected to the archive.
    supplied = data / "one" / ".." if step_back else data
    (before, after)[side]["roots"][data_label]["path"] = str(supplied)
    with pytest.raises(ValueError, match="Overlapping"):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("path,target", [
    ("/srv/data", "/srv/data/copy/data"),
    ("/srv/data/data", "/srv/data"),
])
def test_root_cannot_resolve_to_its_parent_or_descendant(samples, side, path, target):
    _, before, after = samples
    (before, after)[side]["roots"]["controller"].update(
        path=path, resolved_path=target)
    with pytest.raises(ValueError):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("reverse", [False, True])
def test_root_with_canonical_parent_cannot_redirect(samples, side, reverse):
    _, before, after = samples
    data, logs = ("other", "controller") if reverse else ("controller", "other")
    for sample in (before, after):
        sample["roots"][data].update(path="/srv/data", resolved_path="/srv/data")
        sample["roots"][logs].update(path="/alias/logs", resolved_path="/srv/nested/logs")
    assert growth(before, after)["roots"][data]["comparable"]
    (before, after)[side]["roots"][data]["resolved_path"] = "/archive/data"
    with pytest.raises(ValueError, match="resolved"):
        growth(before, after)


def test_cli_rejects_duplicate_nested_keys(tmp_path):
    import json
    import subprocess

    root = tmp_path / "data"
    root.mkdir()
    previous = snapshot({"data": root})
    raw = json.dumps(previous).replace('"errors": 0', '"errors": 1, "errors": 0')
    assert raw != json.dumps(previous)
    previous_file = tmp_path / "previous.json"
    previous_file.write_text(raw)
    output = tmp_path / "output.json"
    result = subprocess.run(
        [sys.executable, "-m", "jev_factorio.storage_audit", "--root", f"data={root}",
         "--previous", str(previous_file), "--output", str(output)],
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "Duplicate JSON key" in result.stderr
    assert not output.exists()


@pytest.mark.parametrize("side", [0, 1])
def test_supplied_alias_cannot_equal_other_target(samples, side):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    rows["controller"].update(path="/alias/data", resolved_path="/data")
    rows["other"].update(path="/data/../data", resolved_path="/archive/data")
    with pytest.raises(ValueError, match="Overlapping"):
        growth(before, after)


def test_deeper_supplied_path_can_pass_through_link_under_other_target(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    archive = tmp_path / "archive"
    (archive / "logs").mkdir(parents=True)
    (data / "link").symlink_to(archive, target_is_directory=True)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    roots = {"data": alias / "data", "logs": data / "link" / "logs"}
    before = snapshot(roots)
    after = snapshot(roots)
    after["at"] = before["at"] + 1
    assert all(row["comparable"] for row in growth(before, after)["roots"].values())


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("path,target", [
    ("/current/..", "/archive"),
    ("/current/../logs", "/archive/logs"),
    ("/current/data/../../..", "/archive"),
    ("/current/../srv/data", "/archive/data"),
])
def test_inferred_parent_steps_rejected(samples, side, reverse, path, target):
    _, before, after = samples
    rows = (before, after)[side]["roots"]
    data, other = ("other", "controller") if reverse else ("controller", "other")
    rows[data].update(path="/current/data", resolved_path="/srv/data")
    rows[other].update(path=path, resolved_path=target)
    with pytest.raises(ValueError):
        growth(before, after)


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
@pytest.mark.parametrize("path,target", [
    ("/current/../logs", "/logs"),
    ("/current/link/..", "/archive"),
])
def test_inferred_parent_preserves_disjoint_roots(samples, path, target):
    _, before, after = samples
    for sample in (before, after):
        sample["roots"]["controller"].update(path="/current/data", resolved_path="/srv/data")
        sample["roots"]["other"].update(path=path, resolved_path=target)
    assert all(row["comparable"] for row in growth(before, after)["roots"].values())


@pytest.mark.skipif(os.name != "posix", reason="POSIX symlink semantics")
@pytest.mark.parametrize("reverse", [False, True])
def test_inferred_parent_through_nested_aliases(samples, reverse):
    _, before, after = samples
    for sample in (before, after):
        rows = sample["roots"]
        rows["controller"].update(path="/srv/link/../logs", resolved_path="/archive/logs")
        rows["other"].update(path="/current/link/data", resolved_path="/archive/nested/data")
        rows["cache"] = dict(rows["other"], path="/current/cache", resolved_path="/srv/cache")
        if reverse:
            sample["roots"] = dict(reversed(rows.items()))
    assert growth(before, after)["roots"]["controller"]["comparable"]
    after["roots"]["controller"]["resolved_path"] = "/wrong/logs"
    with pytest.raises(ValueError, match="resolved"):
        growth(before, after)
