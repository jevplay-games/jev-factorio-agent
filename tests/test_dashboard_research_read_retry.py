"""Polling retries unavailable catalogs without reprocessing unchanged content."""
import json
import os

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import EventWriter, Monitor, project_state
from test_research_catalog import DATA_20, raw_catalog


def read_with_access_time_change(read, path):
    result = read(path)
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns + 2_000_000_000, info.st_mtime_ns))
    return result


def catalog_identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def test_transient_read_error_recovers_unchanged_catalog_and_caches_it(tmp_path, monkeypatch):
    sidecar = tmp_path / rc.FILENAME
    rc.write(sidecar, raw_catalog(DATA_20, researched=['electronics']))
    monitor = Monitor(tmp_path / 'events', research=sidecar)
    read = rc.read
    calls = []

    def flaky(path):
        calls.append(path)
        if len(calls) == 1:
            raise OSError('temporary read failure')
        return read_with_access_time_change(read, path)

    monkeypatch.setattr(rc, 'read', flaky)
    identity = catalog_identity(sidecar)
    monitor.poll()
    assert monitor.snapshot()['view']['research'] == {'status': 'invalid'}
    assert monitor.research_tree is None and monitor.research_state is None
    monitor.poll()
    summary = monitor.snapshot()['view']['research']
    assert summary['status'] == 'ok' and summary['source'] == 'catalog'
    assert summary['path_done'] == 1
    assert catalog_identity(sidecar) == identity
    monitor.poll()
    assert len(calls) == 2


def test_retry_replacement_removal_and_telemetry_precedence(tmp_path, monkeypatch):
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / 'events'
    rc.write(sidecar, raw_catalog(DATA_20, researched=['electronics']))
    read = rc.read
    calls = []
    fail_next = [False]

    def tracked(path):
        calls.append(path)
        if fail_next[0]:
            fail_next[0] = False
            raise OSError('temporary read failure')
        return read_with_access_time_change(read, path)

    monkeypatch.setattr(rc, 'read', tracked)
    with EventWriter(events) as writer:
        writer.emit('observation', 2, state=project_state({
            'tick': 1, 'game_version': '1.1.110', 'researched': ['electronics']}))
        monitor = Monitor(events, research=sidecar)
        monitor.poll()
        assert monitor.snapshot()['view']['research']['status'] == 'version mismatch'
        assert monitor.research_tree is not None and monitor.research_state is not None

        # Replacement is visible, but its first read fails; stale state must disappear.
        rc.write(sidecar, raw_catalog(DATA_20, researched=['automation']))
        identity = catalog_identity(sidecar)
        fail_next[0] = True
        monitor.poll()
        assert monitor.snapshot()['view']['research'] == {'status': 'invalid'}
        assert monitor.research_tree is None and monitor.research_state is None
        monitor.poll()
        assert catalog_identity(sidecar) == identity
        assert monitor.snapshot()['view']['research']['status'] == 'version mismatch'
        writer.emit('observation', 2, state=project_state({
            'tick': 2, 'game_version': '2.0.77', 'researched': ['electronics'],
            'factory': {'research': 'automation', 'research_progress': 0.5}}))
        monitor.poll()
        summary = monitor.snapshot()['view']['research']
        assert summary['status'] == 'ok' and summary['source'] == 'telemetry'
        assert summary['path_done'] == 1
        assert summary['current']['name'] == 'automation'
        assert summary['current']['progress'] == 0.5

        sidecar.unlink()
        monitor.poll()
        assert monitor.snapshot()['view']['research'] == {'status': 'waiting'}
        assert monitor.research_tree is None and monitor.research_state is None
        sidecar.write_text(json.dumps({'schema': 'invalid'}))
        monitor.poll()
        assert monitor.snapshot()['view']['research'] == {'status': 'invalid'}
        invalid_calls = len(calls)
        for _ in range(3):
            monitor.poll()
        assert len(calls) == invalid_calls
        assert monitor.research_tree is None and monitor.research_state is None
        rc.write(sidecar, raw_catalog(DATA_20, researched=['automation']))
        monitor.poll()
        summary = monitor.snapshot()['view']['research']
        assert summary['status'] == 'ok' and summary['source'] == 'telemetry'
        assert summary['current']['name'] == 'automation'
        assert summary['path_done'] == 1
