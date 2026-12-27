import os
import stat
from pathlib import Path

import pytest

from jev_factorio import operational_safety as safety


class FaultStream:
    def __init__(self, stream, primary=None, close_error=None):
        self.stream = stream
        self.primary = primary
        self.close_error = close_error

    def write(self, data):
        if self.primary:
            raise self.primary
        return self.stream.write(data)

    def flush(self):
        return self.stream.flush()

    def fileno(self):
        return self.stream.fileno()

    def close(self):
        self.stream.close()
        if self.close_error:
            raise self.close_error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


@pytest.mark.parametrize('phase', ['write', 'file_sync'])
def test_stream_failure_survives_close(tmp_path, monkeypatch, phase):
    target = tmp_path / 'state.json'
    target.write_text('old')
    primary, cleanup = OSError('primary'), OSError('close')
    fdopen = os.fdopen
    monkeypatch.setattr(safety.os, 'fdopen', lambda fd, mode: FaultStream(
        fdopen(fd, mode), primary if phase == 'write' else None, cleanup))
    if phase == 'file_sync':
        monkeypatch.setattr(safety.os, 'fsync', lambda fd: (_ for _ in ()).throw(primary))
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert target.read_text() == 'old'
    assert list(tmp_path.glob('.safety-*')) == []


def test_replace_failure_survives_unlink(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    target.write_text('old')
    primary, cleanup = OSError('replace'), OSError('unlink')
    monkeypatch.setattr(safety.os, 'replace', lambda *args: (_ for _ in ()).throw(primary))
    monkeypatch.setattr(safety.os, 'unlink', lambda *args: (_ for _ in ()).throw(cleanup))
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert target.read_text() == 'old'


@pytest.mark.skipif(os.name != 'posix', reason='directory sync is POSIX only')
@pytest.mark.parametrize('new_parent', [False, True])
def test_directory_sync_failure_survives_close(tmp_path, monkeypatch, new_parent):
    target = (tmp_path / 'new' if new_parent else tmp_path) / 'state.json'
    if not new_parent:
        target.write_text('old')
    primary, cleanup = OSError('directory sync'), OSError('directory close')
    fsync, close = os.fsync, os.close

    def fail_sync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise primary
        fsync(fd)

    def fail_close(fd):
        is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        close(fd)
        if is_dir:
            raise cleanup

    monkeypatch.setattr(safety.os, 'fsync', fail_sync)
    monkeypatch.setattr(safety.os, 'close', fail_close)
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    if new_parent:
        assert not target.exists()
    else:
        assert safety.read_json(target) == {'new': True}


def test_stream_close_failure_is_reported(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    target.write_text('old')
    failure = OSError('close')
    fdopen = os.fdopen
    monkeypatch.setattr(safety.os, 'fdopen', lambda fd, mode: FaultStream(
        fdopen(fd, mode), close_error=failure))
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is failure
    assert target.read_text() == 'old'


def test_fdopen_failure_closes_raw_descriptor_and_preserves_error(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    primary, cleanup = OSError('fdopen'), OSError('close')
    closed = []
    close = os.close

    def fail_close(fd):
        closed.append(fd)
        close(fd)
        raise cleanup

    monkeypatch.setattr(safety.os, 'fdopen', lambda *args: (_ for _ in ()).throw(primary))
    monkeypatch.setattr(safety.os, 'close', fail_close)
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert len(closed) == 1
    with pytest.raises(OSError):
        os.fstat(closed[0])
    assert not target.exists()


@pytest.mark.skipif(os.name != 'posix', reason='directory sync is POSIX only')
def test_directory_close_failure_after_replace_is_reported(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    failure = OSError('directory close')
    close = os.close

    def fail_close(fd):
        is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        close(fd)
        if is_dir:
            raise failure

    monkeypatch.setattr(safety.os, 'close', fail_close)
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is failure
    assert safety.read_json(target) == {'new': True}


def test_private_round_trip_and_durability_order(tmp_path, monkeypatch):
    target = tmp_path / 'one' / 'two' / 'state.json'
    events = []
    fsync, replace = os.fsync, os.replace

    def record_sync(fd):
        events.append('directory' if stat.S_ISDIR(os.fstat(fd).st_mode) else 'file')
        fsync(fd)

    def record_replace(*args):
        events.append('replace')
        replace(*args)

    monkeypatch.setattr(safety.os, 'fsync', record_sync)
    monkeypatch.setattr(safety.os, 'replace', record_replace)
    value = {'nested': [1, 'test'], 'ok': True}
    safety.atomic_json(target, value)
    assert safety.read_json(target) == value
    if os.name == 'posix':
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
        assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
        assert events == ['directory', 'directory', 'file', 'replace', 'directory']
    else:
        assert events == ['file', 'replace']


def test_failed_fdopen_does_not_close_reused_descriptor(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    other = tmp_path / 'other'
    other.write_text('other')
    primary = OSError('fdopen')
    reused = []

    def fail_fdopen(fd, mode):
        os.close(fd)
        replacement = os.open(other, os.O_RDONLY)
        if replacement != fd:
            os.dup2(replacement, fd)
            os.close(replacement)
        reused.append(fd)
        raise primary

    monkeypatch.setattr(safety.os, 'fdopen', fail_fdopen)
    try:
        with pytest.raises(OSError) as raised:
            safety.atomic_json(target, {'new': True})
        assert raised.value is primary
        assert os.read(reused[0], 5) == b'other'
        assert not target.exists()
    finally:
        if reused:
            os.close(reused[0])


def test_identity_failure_closes_raw_descriptor(tmp_path, monkeypatch):
    primary = OSError('identity')
    fstat = os.fstat
    descriptors = []
    mkstemp = safety.tempfile.mkstemp

    def make_temp(*args, **kwargs):
        fd, path = mkstemp(*args, **kwargs)
        descriptors.append(fd)
        return fd, path

    def fail_identity(fd):
        if fd in descriptors:
            raise primary
        return fstat(fd)

    monkeypatch.setattr(safety.tempfile, 'mkstemp', make_temp)
    monkeypatch.setattr(safety.os, 'fstat', fail_identity)
    with pytest.raises(OSError) as raised:
        safety.atomic_json(tmp_path / 'state.json', {'new': True})
    assert raised.value is primary
    with pytest.raises(OSError):
        fstat(descriptors[0])


def test_replace_failure_keeps_substituted_temporary(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    target.write_text('old')
    other = tmp_path / 'other'
    other.write_text('evidence')
    primary = OSError('replace')
    real_replace = os.replace
    temporary = []

    def substitute(source, destination):
        temporary.append(source)
        os.unlink(source)
        real_replace(other, source)
        raise primary

    monkeypatch.setattr(safety.os, 'replace', substitute)
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert target.read_text() == 'old'
    assert Path(temporary[0]).read_text() == 'evidence'


@pytest.mark.skipif(os.name != 'posix', reason='directory sync is POSIX only')
def test_parent_directory_close_failure_stops_before_write(tmp_path, monkeypatch):
    target = tmp_path / 'new' / 'state.json'
    failure = OSError('directory close')
    close = os.close

    def fail_close(fd):
        is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        close(fd)
        if is_dir:
            raise failure

    monkeypatch.setattr(safety.os, 'close', fail_close)
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is failure
    assert not target.exists()
    assert list(target.parent.glob('.safety-*')) == []
