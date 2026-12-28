"""Publication exposes only fully prepared acceptance evidence."""
import hashlib
import os
import stat
import time

import pytest

from jev_factorio import acceptance_capture, acceptance_io
from test_native_acceptance import source_files


class FailingStream:
    def __init__(self, stream, failure):
        self.stream = stream
        self.failure = failure

    def __enter__(self):
        self.stream.__enter__()
        return self

    def __exit__(self, *args):
        return self.stream.__exit__(*args)

    def write(self, raw):
        if self.failure == 'write':
            self.stream.write(raw[:2])
            raise OSError('injected write failure')
        if self.failure == 'short':
            return self.stream.write(raw[:2])
        return self.stream.write(raw)

    def flush(self):
        if self.failure == 'flush':
            raise OSError('injected flush failure')
        return self.stream.flush()

    def fileno(self):
        return self.stream.fileno()


@pytest.mark.parametrize('failure', ['write', 'short', 'flush', 'sync'])
def test_failure_never_publishes_and_cleans_only_own_temp(tmp_path, monkeypatch, failure):
    target = tmp_path / 'marker'
    other = tmp_path / 'unrelated'
    other.write_bytes(b'untouched')
    fdopen = acceptance_io.os.fdopen
    monkeypatch.setattr(acceptance_io.os, 'fdopen',
                        lambda fd, mode: FailingStream(fdopen(fd, mode), failure))
    if failure == 'sync':
        def fail_sync(fd):
            raise OSError('injected sync failure')
        monkeypatch.setattr(acceptance_io.os, 'fsync', fail_sync)
    with pytest.raises(OSError):
        acceptance_io.write_new(target, b'complete bytes')
    assert not target.exists()
    assert list(tmp_path.iterdir()) == [other]
    assert other.read_bytes() == b'untouched'


@pytest.mark.parametrize('symlink', [False, True])
def test_existing_destination_is_preserved(tmp_path, symlink):
    target = tmp_path / 'marker'
    original = tmp_path / 'original'
    original.write_bytes(b'original')
    if symlink:
        target.symlink_to(original)
    else:
        target.write_bytes(b'existing')
    with pytest.raises(FileExistsError):
        acceptance_io.write_new(target, b'new')
    assert original.read_bytes() == b'original'
    assert target.is_symlink() if symlink else target.read_bytes() == b'existing'
    assert {p.name for p in tmp_path.iterdir()} == {'marker', 'original'}


def test_competing_creator_wins_without_modification(tmp_path, monkeypatch):
    target = tmp_path / 'marker'
    link = os.link
    def compete(source, destination, *args, **kwargs):
        target.write_bytes(b'competitor')
        return link(source, destination, *args, **kwargs)
    monkeypatch.setattr(acceptance_io.os, 'link', compete)
    with pytest.raises(FileExistsError):
        acceptance_io.write_new(target, b'ours')
    assert target.read_bytes() == b'competitor'
    assert list(tmp_path.iterdir()) == [target]


def test_success_is_private_and_exact(tmp_path):
    target = tmp_path / 'marker'
    acceptance_io.write_new(target, b'complete\x00bytes')
    assert target.read_bytes() == b'complete\x00bytes'
    assert stat.S_IMODE(target.stat().st_mode) & 0o077 == 0
    assert list(tmp_path.iterdir()) == [target]


def test_failed_completion_marker_rejects_capture(tmp_path, monkeypatch):
    args, _ = source_files(tmp_path / 'inputs', span=1800)
    write = acceptance_capture.write_new
    def fail_marker(path, raw, **kwargs):
        if path.name == 'SHA256SUMS':
            with monkeypatch.context() as patch:
                def fail_sync(fd):
                    raise OSError('injected marker sync failure')
                patch.setattr(acceptance_io.os, 'fsync', fail_sync)
                write(path, raw, **kwargs)
        else:
            write(path, raw, **kwargs)
    monkeypatch.setattr(acceptance_capture, 'write_new', fail_marker)
    with pytest.raises(OSError, match='marker sync'):
        acceptance_capture.capture(**args, environ={})
    assert not (args['output'] / 'SHA256SUMS').exists()
    assert {p.name for p in args['output'].iterdir()} == acceptance_capture.FILES
    with pytest.raises(ValueError, match='missing capture files'):
        acceptance_capture.verify(args['output'])


def test_capture_through_symlink_then_parent(tmp_path):
    args, _ = source_files(tmp_path / 'inputs', span=1800)
    private = tmp_path / 'private'
    (private / 'current').mkdir(parents=True)
    (private / 'captures').mkdir()
    latest = tmp_path / 'latest'
    latest.symlink_to(private / 'current', target_is_directory=True)
    args['output'] = latest / '..' / 'captures' / 'trial-01'

    acceptance_capture.capture(**args, environ={})

    actual = private / 'captures' / 'trial-01'
    assert acceptance_capture.verify(actual) == acceptance_capture.verify(args['output'])
    assert not (tmp_path / 'captures').exists()


def test_successful_capture_has_exact_checksums(tmp_path):
    args, _ = source_files(tmp_path / 'inputs', span=1800)
    acceptance_capture.capture(**args, environ={})
    directory = args['output']
    expected = ''.join(hashlib.sha256((directory / name).read_bytes()).hexdigest()
                       + '  ' + name + '\n' for name in sorted(acceptance_capture.FILES)).encode()
    assert (directory / 'SHA256SUMS').read_bytes() == expected
    assert acceptance_capture.verify(directory)['bundle_sha256'] == hashlib.sha256(expected).hexdigest()


def test_marker_is_verifiable_at_publication_even_if_cleanup_fails(tmp_path, monkeypatch):
    args, _ = source_files(tmp_path / 'inputs', span=1800)
    link, unlink = os.link, os.unlink
    observed = []

    def verify_on_link(source, destination, *args, **kwargs):
        result = link(source, destination, *args, **kwargs)
        if destination.name == 'SHA256SUMS':
            observed.append(acceptance_capture.verify(destination.parent))
        return result

    def fail_marker_cleanup(path, *args, **kwargs):
        if observed and os.path.basename(path).startswith('.acceptance-'):
            raise OSError('injected cleanup failure')
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(acceptance_io.os, 'link', verify_on_link)
    monkeypatch.setattr(acceptance_io.os, 'unlink', fail_marker_cleanup)
    with pytest.raises(OSError, match='cleanup failure'):
        acceptance_capture.capture(**args, environ={})
    assert len(observed) == 1
    assert acceptance_capture.verify(args['output']) == observed[0]


def overlap_marker_cleanup(monkeypatch, verifier):
    """Run a verifier while the publisher removes the marker's staging link."""
    link, unlink, fstat = os.link, os.unlink, os.fstat
    observed = []
    removed = []

    def verify_on_link(source, destination, *args, **kwargs):
        result = link(source, destination, *args, **kwargs)
        if destination.name == 'SHA256SUMS':
            marker = os.stat(destination)
            calls = 0
            def cleanup_during_read(fd):
                nonlocal calls
                current = fstat(fd)
                if (current.st_dev, current.st_ino) == (marker.st_dev, marker.st_ino):
                    calls += 1
                    if calls == 2:
                        time.sleep(0.01)  # Ensure the filesystem records a distinct ctime.
                        unlink(source)
                        removed.append(source)
                        return fstat(fd)
                return current
            with monkeypatch.context() as patch:
                patch.setattr(acceptance_io.os, 'fstat', cleanup_during_read)
                observed.append(verifier(destination.parent))
            assert calls >= 2 and removed
        return result

    def cleanup_once(path, *args, **kwargs):
        if path in removed:
            return
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(acceptance_io.os, 'link', verify_on_link)
    monkeypatch.setattr(acceptance_io.os, 'unlink', cleanup_once)
    return observed


def test_acceptance_verifier_overlaps_marker_cleanup(tmp_path, monkeypatch):
    args, _ = source_files(tmp_path / 'inputs', span=1800)
    observed = overlap_marker_cleanup(monkeypatch, acceptance_capture.verify)
    acceptance_capture.capture(**args, environ={})
    assert observed == [acceptance_capture.verify(args['output'])]


def test_marker_cleanup_retry_rejects_changed_content(tmp_path, monkeypatch):
    marker = tmp_path / 'SHA256SUMS'
    staging = tmp_path / 'staging'
    marker.write_bytes(b'original')
    os.link(marker, staging)
    initial = marker.stat()
    fstat = os.fstat
    calls = 0

    def change_during_read(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            time.sleep(0.01)
            marker.write_bytes(b'modified')
            os.utime(marker, ns=(initial.st_atime_ns, initial.st_mtime_ns))
            os.unlink(staging)
        return fstat(fd)

    monkeypatch.setattr(acceptance_io.os, 'fstat', change_during_read)
    with pytest.raises(ValueError, match='Input changed'):
        acceptance_io.stable_read(marker, marker_cleanup=True)
