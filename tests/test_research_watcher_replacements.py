"""Offline watcher replacements are visible to one telemetry-free dashboard."""
import json
import sys
from types import SimpleNamespace

import pytest

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import Monitor
from test_research_catalog import DATA_20, raw_catalog


def _catalog(tick, researched, current=None, progress=None):
    raw = raw_catalog(DATA_20)
    raw['state'] = {'tick': tick, 'researched': researched,
                    'current': current, 'progress': progress}
    return raw


def _client(monkeypatch, exports):
    commands = []
    scripted = iter(exports)

    def send(command):
        commands.append(command)
        return json.dumps(next(scripted))

    monkeypatch.setenv('JEV_RCON_PASSWORD', 'offline-fixture')
    monkeypatch.setitem(sys.modules, 'factorio_rcon', SimpleNamespace(
        RCONClient=lambda *args: SimpleNamespace(send_command=send)))
    return commands


def test_watcher_replaces_catalog_through_trigger_current_and_completion(tmp_path, monkeypatch):
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / 'events'
    events.write_text('')
    monitor = Monitor(events, research=sidecar)
    path = sorted(rc.Tree(rc.parse(raw_catalog(DATA_20))).path)
    exports = [_catalog(10, []),
               _catalog(20, ['electronics', 'automation-science-pack'], 'automation', .25),
               _catalog(30, path)]
    commands = _client(monkeypatch, exports)
    sleeps, views, sidecar_states = [], [], []

    def sleep(seconds):
        sleeps.append(seconds)
        sidecar_states.append(rc.read(sidecar)['state'])
        monitor.poll()
        views.append(monitor.snapshot()['view']['research'])
        if len(sleeps) == len(exports):
            raise RuntimeError('bounded watcher stop')

    monkeypatch.setattr(rc.time, 'sleep', sleep)
    with pytest.raises(RuntimeError, match='bounded watcher stop'):
        rc.main(['--out', str(sidecar), '--watch', '3'])

    assert commands == ['/sc ' + rc.lua_source()] * 3
    assert sleeps == [3.0] * 3
    assert [state['tick'] for state in sidecar_states] == [10, 20, 30]
    assert all(view['status'] == 'ok' and view['source'] == 'catalog'
               and view['version_identity'] == 'catalog-only' for view in views)
    trigger = views[0]['current']
    assert trigger['name'] == 'electronics'
    assert trigger['trigger'] == {'type': 'craft-item', 'item': 'copper-cable', 'count': 10}
    assert trigger['progress'] is None and trigger['on_path']
    ordinary = views[1]['current']
    assert ordinary['name'] == 'automation' and ordinary['progress'] == .25
    assert ordinary['trigger'] is None
    assert views[2]['path_done'] == views[2]['path_total'] == len(path)
    assert views[2]['current'] is None


def test_invalid_later_export_preserves_last_valid_sidecar(tmp_path, monkeypatch):
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / 'events'
    events.write_text('')
    monitor = Monitor(events, research=sidecar)
    valid = _catalog(10, [])
    malformed = _catalog(20, ['electronics'])
    malformed['science_packs'] = ['invalid']
    commands = _client(monkeypatch, [valid, malformed])
    sleeps, saved = [], []

    def sleep(seconds):
        sleeps.append(seconds)
        saved.append(sidecar.read_bytes())
        monitor.poll()
        assert monitor.snapshot()['view']['research']['current']['name'] == 'electronics'

    monkeypatch.setattr(rc.time, 'sleep', sleep)
    with pytest.raises(ValueError, match='Invalid science pack table'):
        rc.main(['--out', str(sidecar), '--watch', '3'])

    assert commands == ['/sc ' + rc.lua_source()] * 2
    assert sleeps == [3.0]
    assert sidecar.read_bytes() == saved[0]
    assert rc.read(sidecar)['state'] == rc.parse(valid)['state']
    monitor.poll()
    research = monitor.snapshot()['view']['research']
    assert research['status'] == 'ok' and research['source'] == 'catalog'
    assert research['current']['name'] == 'electronics'
