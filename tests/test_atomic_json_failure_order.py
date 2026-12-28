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
    monkeypatch.setattr(safety.os, 'fdopen', lambda fd, mode, **kwargs: FaultStream(
        fdopen(fd, mode, **kwargs), primary if phase == 'write' else None, cleanup))
    if phase == 'file_sync':
        monkeypatch.setattr(safety.os, 'fsync', lambda fd: (_ for _ in ()).throw(primary))
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert target.read_text() == 'old'
    temporary, = tmp_path.glob('.safety-*')
    assert temporary.is_file()


@pytest.mark.parametrize('phase', ['write', 'file_sync'])
def test_stream_failure_closes_descriptor_without_unlink(tmp_path, monkeypatch, phase):
    target = tmp_path / 'state.json'
    target.write_text('old')
    primary = OSError('primary')
    descriptors, closed, unlinked = [], [], []
    mkstemp, fdopen, close = safety.tempfile.mkstemp, os.fdopen, os.close

    def make_temp(*args, **kwargs):
        fd, path = mkstemp(*args, **kwargs)
        descriptors.append(fd)
        return fd, path

    def record_close(fd):
        if fd in descriptors:
            closed.append(fd)
        close(fd)

    monkeypatch.setattr(safety.tempfile, 'mkstemp', make_temp)
    monkeypatch.setattr(safety.os, 'fdopen', lambda fd, mode, **kwargs: FaultStream(
        fdopen(fd, mode, **kwargs), primary if phase == 'write' else None))
    if phase == 'file_sync':
        monkeypatch.setattr(safety.os, 'fsync', lambda fd: (_ for _ in ()).throw(primary))
    monkeypatch.setattr(safety.os, 'unlink', unlinked.append)
    monkeypatch.setattr(safety.os, 'close', record_close)
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert target.read_text() == 'old'
    assert unlinked == []
    assert closed == descriptors
    with pytest.raises(OSError):
        os.fstat(descriptors[0])


def test_replace_failure_retains_unverifiable_temporary(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    target.write_text('old')
    primary = OSError('replace')
    monkeypatch.setattr(safety.os, 'replace', lambda *args, **kwargs: (_ for _ in ()).throw(primary))
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert target.read_text() == 'old'
    temporary, = tmp_path.glob('.safety-*')
    assert safety.read_json(temporary) == {'new': True}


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

    with monkeypatch.context() as patch:
        patch.setattr(safety.os, 'fsync', fail_sync)
        patch.setattr(safety.os, 'close', fail_close)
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
    monkeypatch.setattr(safety.os, 'fdopen', lambda fd, mode, **kwargs: FaultStream(
        fdopen(fd, mode, **kwargs), close_error=failure))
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

    monkeypatch.setattr(safety.os, 'fdopen', lambda *args, **kwargs: (_ for _ in ()).throw(primary))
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

    with monkeypatch.context() as patch:
        patch.setattr(safety.os, 'close', fail_close)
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


def test_failed_fdopen_retains_raw_ownership_and_independent_reader(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    primary = OSError('fdopen')
    readers = []
    mkstemp = safety.tempfile.mkstemp
    temporary = []

    def make_temp(*args, **kwargs):
        fd, path = mkstemp(*args, **kwargs)
        temporary.append(path)
        return fd, path

    def fail_fdopen(fd, mode, *, closefd):
        assert closefd is False
        readers.append(os.open(temporary[0], os.O_RDONLY))
        assert readers[0] != fd  # The original descriptor remains owned.
        raise primary

    monkeypatch.setattr(safety.tempfile, 'mkstemp', make_temp)
    monkeypatch.setattr(safety.os, 'fdopen', fail_fdopen)
    try:
        with pytest.raises(OSError) as raised:
            safety.atomic_json(target, {'new': True})
        assert raised.value is primary
        assert os.read(readers[0], 1) == b''
        assert not target.exists()
    finally:
        for fd in readers:
            os.close(fd)


@pytest.mark.skipif(os.name != 'posix', reason='requires replacing an open file')
def test_sync_failure_preserves_entry_swapped_after_stat(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    target.write_text('old')
    evidence = tmp_path / 'other'
    evidence.write_text('evidence')
    primary = OSError('sync')
    real_stat = os.stat

    def swap_after_stat(path, *args, **kwargs):
        nonlocal evidence
        info = real_stat(path, *args, **kwargs)
        if isinstance(path, (str, Path)) and Path(path).name.startswith('.safety-'):
            os.replace(evidence, path)
            evidence = Path(path)
        return info

    def fail_sync(fd):
        raise primary

    with monkeypatch.context() as patch:
        patch.setattr(safety.os, 'stat', swap_after_stat)
        patch.setattr(safety.os, 'fsync', fail_sync)
        with pytest.raises(OSError) as raised:
            safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert target.read_text() == 'old'
    # If cleanup never inspects the name, the evidence stays at its original path.
    assert evidence.read_text() == 'evidence'
    temporary, = tmp_path.glob('.safety-*')
    assert temporary.is_file()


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


def test_replace_failure_keeps_immediately_recreated_temporary(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    target.write_text('old')
    primary = OSError('replace')
    temporary = []

    def substitute(source, destination):
        temporary.append(Path(source))
        os.unlink(source)
        Path(source).write_text('evidence')
        raise primary

    monkeypatch.setattr(safety.os, 'replace', substitute)
    with pytest.raises(OSError) as raised:
        safety.atomic_json(target, {'new': True})
    assert raised.value is primary
    assert target.read_text() == 'old'
    assert temporary[0].read_text() == 'evidence'


@pytest.mark.parametrize('existing', [False, True])
def test_raw_close_failure_prevents_replace(tmp_path, monkeypatch, existing):
    target = tmp_path / 'state.json'
    if existing:
        target.write_text('old')
    failure = OSError('raw close')
    close = os.close
    closed = []

    def fail_file_close(fd):
        closed.append(fd)
        close(fd)
        raise failure

    def unexpected_replace(*args):
        pytest.fail('replacement attempted before successful close')

    with monkeypatch.context() as patch:
        patch.setattr(safety.os, 'close', fail_file_close)
        patch.setattr(safety.os, 'replace', unexpected_replace)
        with pytest.raises(OSError) as raised:
            safety.atomic_json(target, {'new': True})
    assert raised.value is failure
    assert len(closed) == 1
    with pytest.raises(OSError):
        os.fstat(closed[0])
    if existing:
        assert target.read_text() == 'old'
    else:
        assert not target.exists()
    temporary, = tmp_path.glob('.safety-*')
    assert safety.read_json(temporary) == {'new': True}


@pytest.mark.skipif(os.name != 'posix', reason='directory sync is POSIX only')
def test_directory_sync_with_one_descriptor_available(tmp_path, monkeypatch):
    import errno

    target = tmp_path / 'state.json'
    mkstemp, open_file, close = safety.tempfile.mkstemp, os.open, os.close
    owned = []
    events = []

    def make_temp(*args, **kwargs):
        fd, path = mkstemp(*args, **kwargs)
        owned.append(fd)
        return fd, path

    def limited_open(path, flags, *args, **kwargs):
        if flags & os.O_DIRECTORY:
            events.append('directory open')
            if owned:
                raise OSError(errno.EMFILE, 'descriptor limit')
        return open_file(path, flags, *args, **kwargs)

    def record_close(fd):
        if owned and fd == owned[0]:
            events.append('file close')
            owned.clear()
        close(fd)

    with monkeypatch.context() as patch:
        patch.setattr(safety.tempfile, 'mkstemp', make_temp)
        patch.setattr(safety.os, 'open', limited_open)
        patch.setattr(safety.os, 'close', record_close)
        safety.atomic_json(target, {'new': True})
    assert events == ['file close', 'directory open']
    assert safety.read_json(target) == {'new': True}
