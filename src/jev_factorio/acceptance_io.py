"""Local evidence IO; no backend initialization, shell commands or network."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import stat

MAX_JSON = 16 * 1024 * 1024
MAX_LOG = 256 * 1024 * 1024
MAX_RECORDS = 50000
MAX_JSON_DEPTH = 64


def canonical(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False) + '\n').encode()


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def load_json(raw: bytes | str):
    # Match json.loads' byte encoding detection before scanning structural tokens.
    # Count containers, ignoring quoted content and escaped quotes. A root
    # container is at depth zero, so 65 nested empty containers are permitted.
    text = raw if isinstance(raw, str) else raw.decode(json.detect_encoding(raw), 'surrogatepass')
    nesting = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '[{':
            nesting += 1
            if nesting > MAX_JSON_DEPTH + 1:
                raise ValueError('JSON nesting budget exceeded')
        elif char in ']}':
            nesting = max(0, nesting - 1)

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result
    def invalid(_):
        raise ValueError('Non-finite JSON value')
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    def validate(node, depth=0):
        if depth > MAX_JSON_DEPTH:
            raise ValueError('JSON nesting budget exceeded')
        if type(node) is float and not math.isfinite(node):
            raise ValueError('Non-finite JSON value')
        if isinstance(node, dict):
            for item in node.values(): validate(item, depth + 1)
        elif isinstance(node, list):
            for item in node: validate(item, depth + 1)
    validate(value)
    return value


def _same_regular_entry(path: Path, descriptor_stat: os.stat_result) -> bool:
    entry = path.lstat()
    return (stat.S_ISREG(entry.st_mode)
            and (entry.st_dev, entry.st_ino) == (descriptor_stat.st_dev, descriptor_stat.st_ino))


def stable_read(path: Path, maximum: int = MAX_JSON, *, private: bool = False,
                marker_cleanup: bool = False) -> bytes:
    """Reject symlink/nonregular endpoints and reads changed during collection."""
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    with os.fdopen(descriptor, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
            raise ValueError('Input is not a bounded regular file')
        if private and (before.st_mode & 0o077 or before.st_uid != os.geteuid()):
            raise ValueError('Private configuration must be owned by this user with mode 0600 or stricter')
        raw = stream.read(maximum + 1)
        after = os.fstat(stream.fileno())
        same_entry = _same_regular_entry(path, after)
        # A published marker can lose its staging link during this read. Only
        # allow that transition after an identical, stable read of the same inode.
        unchanged = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns',
                     'st_mode', 'st_uid', 'st_gid')
        if (marker_cleanup and same_entry and before.st_nlink == 2 and after.st_nlink == 1
                and before.st_ctime_ns != after.st_ctime_ns
                and all(getattr(before, k) == getattr(after, k) for k in unchanged)
                and len(raw) == before.st_size and len(raw) <= maximum):
            # Bypass the buffered reader so the retry actually reads the inode.
            os.lseek(stream.fileno(), 0, os.SEEK_SET)
            chunks = []
            remaining = maximum + 1
            while remaining:
                chunk = os.read(stream.fileno(), min(remaining, 1024 * 1024))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            retry = b''.join(chunks)
            final = os.fstat(stream.fileno())
            stable_keys = unchanged + ('st_ctime_ns', 'st_nlink')
            if (retry == raw and _same_regular_entry(path, final)
                    and all(getattr(after, k) == getattr(final, k) for k in stable_keys)):
                return raw
    keys = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
    if (not same_entry or len(raw) > maximum or len(raw) != before.st_size
            or any(getattr(before, k) != getattr(after, k) for k in keys)):
        raise ValueError('Input changed during capture')
    return raw


def hash_file(path: Path, maximum: int = 16 * 1024**3) -> dict:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0))
    digest, size = hashlib.sha256(), 0
    with os.fdopen(descriptor, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= maximum:
            raise ValueError('Save is not a bounded nonempty regular file')
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            size += len(chunk)
            if size > maximum: raise ValueError('Save size exceeded budget')
            digest.update(chunk)
        after = os.fstat(stream.fileno())
        same_entry = _same_regular_entry(path, after)
    if not same_entry or size != before.st_size or any(getattr(before, k) != getattr(after, k)
            for k in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')):
        raise ValueError('Save changed during capture')
    return {'sha256': digest.hexdigest(), 'bytes': size}


def records(raw: bytes) -> list[dict]:
    if not raw or len(raw) > MAX_LOG or not raw.endswith(b'\n'):
        raise ValueError('Expected a bounded complete JSONL stream')
    from .wait_record_codec import decode_jsonl
    try:
        return decode_jsonl(raw, 'gameplay', max_line=MAX_JSON, max_records=MAX_RECORDS)
    except ValueError as error:
        raise ValueError('Invalid, oversized, or unreconstructable gameplay JSONL') from error


def write_new_report(path: Path, report: dict) -> None:
    """Create a private standalone JSON report without capture publication support."""
    raw = canonical(report)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def write_new(path: Path, raw: bytes, *, staging_dir: Path | None = None) -> None:
    # An unnamed inode cannot be replaced through a shared parent directory.
    # Linking through procfs publishes that exact open inode without overwrite.
    directory = (staging_dir or path.parent).resolve(strict=True)
    descriptor = os.open(directory, os.O_TMPFILE | os.O_WRONLY, 0o600)
    try:
        stream = os.fdopen(descriptor, 'wb')
    except BaseException:
        os.close(descriptor)
        raise
    with stream:
        if stream.write(raw) != len(raw):
            raise OSError('Incomplete acceptance file write')
        stream.flush()
        os.fsync(stream.fileno())
        proc_fd = os.open('/proc/self/fd', os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.link(str(stream.fileno()), path, src_dir_fd=proc_fd, follow_symlinks=True)
        finally:
            os.close(proc_fd)
