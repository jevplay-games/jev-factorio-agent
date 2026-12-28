"""Failures in optional setup diagnostics must not affect controller outcomes."""
import json
import os
import stat

import pytest

from jev_factorio import setup_timing
from jev_factorio.setup_timing import STAGES, SetupTiming


def make_timing(path):
    walls = iter(range(100, 100 + 10 * len(STAGES), 10))
    cpus = iter(range(20, 20 + 3 * len(STAGES), 3))
    threads = iter(range(10, 10 + 2 * len(STAGES), 2))
    timing = SetupTiming(path, wall_clock=walls.__next__, cpu_clock=cpus.__next__,
                         thread_clock=threads.__next__)
    for stage in STAGES:
        timing.mark(stage)
    return timing


def assert_clean(directory, expected=()):
    assert {p.name for p in directory.iterdir()} == set(expected)


def test_serialization_failure_removes_partial_temp_and_publishes_nothing(tmp_path, monkeypatch):
    timing = make_timing(tmp_path / 'timing.json')
    called = []

    def broken_dump(result, stream, **kwargs):
        called.append(True)
        stream.write('{"partial":')
        raise TypeError('cannot serialize')

    monkeypatch.setattr(setup_timing.json, 'dump', broken_dump)
    assert timing.write() is None
    assert called == [True]
    assert_clean(tmp_path)


def test_file_sync_failure_removes_temp_and_publishes_nothing(tmp_path, monkeypatch):
    timing = make_timing(tmp_path / 'timing.json')
    calls = []

    def broken_fsync(fd):
        assert stat.S_ISREG(os.fstat(fd).st_mode)
        calls.append(fd)
        raise OSError('file sync failed')

    monkeypatch.setattr(setup_timing.os, 'fsync', broken_fsync)
    assert timing.write() is None
    assert len(calls) == 1
    assert_clean(tmp_path)


@pytest.mark.skipif(not hasattr(os, 'link'), reason='hard links unavailable')
def test_link_failure_removes_temp_and_publishes_nothing(tmp_path, monkeypatch):
    timing = make_timing(tmp_path / 'timing.json')
    calls = []

    def broken_link(source, destination):
        assert source.exists()
        assert not destination.exists()
        calls.append((source, destination))
        raise OSError('link failed')

    monkeypatch.setattr(setup_timing.os, 'link', broken_link)
    assert timing.write() is None
    assert len(calls) == 1
    assert_clean(tmp_path)


@pytest.mark.skipif(not hasattr(os, 'link'), reason='hard links unavailable')
def test_competing_publisher_wins_exclusive_link(tmp_path, monkeypatch):
    destination = tmp_path / 'timing.json'
    timing = make_timing(destination)
    real_link = os.link
    competitor = b'other publisher\x00bytes\n'
    calls = []

    def competing_link(source, target):
        assert not target.exists()
        target.write_bytes(competitor)
        calls.append(True)
        return real_link(source, target)

    monkeypatch.setattr(setup_timing.os, 'link', competing_link)
    assert timing.write() is None
    assert calls == [True]
    assert destination.read_bytes() == competitor
    assert_clean(tmp_path, {'timing.json'})


@pytest.mark.skipif(os.name != 'posix' or not hasattr(os, 'link'),
                    reason='requires POSIX directory descriptors and hard links')
def test_directory_sync_failure_keeps_complete_published_document(tmp_path, monkeypatch):
    destination = tmp_path / 'timing.json'
    timing = make_timing(destination)
    expected = timing.result()
    real_fsync = os.fsync
    directory_fds = []
    file_syncs = []

    def failing_directory_sync(fd):
        mode = os.fstat(fd).st_mode
        if stat.S_ISDIR(mode):
            directory_fds.append(fd)
            assert json.loads(destination.read_text(encoding='utf-8')) == expected
            raise OSError('directory sync failed')
        assert stat.S_ISREG(mode)
        file_syncs.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(setup_timing.os, 'fsync', failing_directory_sync)
    assert timing.write() is None
    assert len(file_syncs) == len(directory_fds) == 1
    with pytest.raises(OSError):
        os.fstat(directory_fds[0])
    assert json.loads(destination.read_text(encoding='utf-8')) == expected
    assert expected['status'] == 'complete'
    assert_clean(tmp_path, {'timing.json'})


def test_failed_publication_in_finally_preserves_original_exception(tmp_path, monkeypatch):
    timing = make_timing(tmp_path / 'timing.json')
    original = RuntimeError('controller failed')
    calls = []

    def broken_dump(result, stream, **kwargs):
        stream.write('{')
        calls.append(True)
        raise ValueError('diagnostic failed')

    monkeypatch.setattr(setup_timing.json, 'dump', broken_dump)
    with pytest.raises(RuntimeError) as caught:
        try:
            raise original
        finally:
            timing.write()
    assert caught.value is original
    assert calls == [True]
    assert_clean(tmp_path)
