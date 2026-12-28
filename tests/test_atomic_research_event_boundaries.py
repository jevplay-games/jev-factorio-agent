"""Offline atomic-wire research observations through the real dashboard pipeline."""

import copy

import pytest

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import EventWriter, Monitor, project_state
from test_atomic_observation import setup


def names(count):
    return [f'tech-{number}' for number in range(count)]


def catalog(path, technologies):
    rc.write(path, {
        'schema': rc.SCHEMA, 'version': '2.0.77', 'mods': {'base': '2.0.77'},
        'technologies': {name: {'essential': True} for name in technologies},
        'science_packs': {},
    })


def wire_observation(payload, tick, researched):
    payload['tick'] = tick
    payload['controls']['tick'] = tick
    payload['factory']['tick'] = tick
    payload['factory']['researched'] = researched


def assert_view(view, tick, researched):
    assert view['state']['tick'] == tick
    assert view['state']['session_id'] == 'atomic-fixture'
    assert view['state']['game_version'] == '2.0.77'
    assert view['state']['researched'] == researched
    assert view['research']['status'] == 'ok'
    assert view['research']['source'] == 'telemetry'
    assert view['research']['version_identity'] == 'matched'
    assert view['research']['path_done'] == len(researched)


@pytest.mark.parametrize('count', [129, 4096, 4097, 5000])
def test_atomic_research_reaches_viewer_intact(monkeypatch, tmp_path, count):
    researched = names(count)
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / 'events'
    catalog(sidecar, researched)
    backend, _, payload, calls = setup(monkeypatch)
    wire_observation(payload, 50, researched)

    with EventWriter(events) as writer:
        monitor = Monitor(events, research=sidecar)
        state = backend.observe()
        assert len(calls) == 1
        assert state.tick == 50 and state.researched == researched
        assert state.factory['researched'] == researched
        writer.emit('observation', 2, state=project_state(state.for_jev()))
        monitor.poll()
        assert_view(monitor.snapshot()['view'], 50, researched)


def test_oversized_atomic_research_does_not_publish_and_recovers(monkeypatch, tmp_path):
    all_names = names(5001)
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / 'events'
    catalog(sidecar, all_names[:5000])
    backend, native, payload, calls = setup(monkeypatch)

    with EventWriter(events) as writer:
        monitor = Monitor(events, research=sidecar)
        wire_observation(payload, 50, all_names[:129])
        previous = backend.observe()
        assert len(calls) == 1
        writer.emit('observation', 2, state=project_state(previous.for_jev()))
        monitor.poll()
        assert_view(monitor.snapshot()['view'], 50, all_names[:129])
        previous_view = copy.deepcopy(monitor.snapshot()['view'])
        previous_event_bytes = events.read_bytes()
        identity = native._coherent_identity

        wire_observation(payload, 51, all_names)
        with pytest.raises(ValueError, match='Invalid atomic research state'):
            state = backend.observe()
            writer.emit('observation', 2, state=project_state(state.for_jev()))
        assert len(calls) == 2
        assert native._coherent_identity == identity and native._coherent_tick == 50
        assert previous.tick == 50 and previous.researched == all_names[:129]
        assert previous.factory['researched'] == all_names[:129]
        assert events.read_bytes() == previous_event_bytes
        monitor.poll()
        assert monitor.snapshot()['view'] == previous_view

        wire_observation(payload, 52, all_names[:130])
        recovered = backend.observe()
        assert len(calls) == 3
        writer.emit('observation', 2, state=project_state(recovered.for_jev()))
        monitor.poll()
        assert_view(monitor.snapshot()['view'], 52, all_names[:130])
