"""Research bounds across the atomic transport and dashboard telemetry."""
import copy

import pytest

from jev_factorio import research_catalog
from jev_factorio.dashboard import EventWriter, Monitor, project_state
from test_atomic_observation import setup


def names(count):
    return [f'tech-{n}' for n in range(count)]


@pytest.mark.parametrize('count', [4096, 4097, 5000])
def test_distinct_research_names_reach_both_snapshot_views(monkeypatch, tmp_path, count):
    backend, _, payload, calls = setup(monkeypatch)
    expected = names(count)
    payload['factory']['researched'] = expected

    state = backend.observe()
    rendered = state.for_jev()
    assert state.researched == state.factory['researched'] == expected
    assert rendered['researched'] == rendered['factory']['researched'] == expected
    assert len(calls) == 1

    if count == 5000:
        sidecar, events = tmp_path / research_catalog.FILENAME, tmp_path / 'events'
        research_catalog.write(sidecar, {
            'schema': research_catalog.SCHEMA, 'version': '2.0.77',
            'mods': {'base': '2.0.77'},
            'technologies': {name: {'essential': True} for name in expected},
            'science_packs': {},
        })
        with EventWriter(events) as writer:
            writer.emit('observation', 2, state=project_state(rendered))
            assert not writer.disabled
        monitor = Monitor(events, research=sidecar)
        monitor.poll()
        view = monitor.snapshot()['view']
        assert view['state']['researched'] == expected
        assert view['research']['status'] == 'ok'
        assert view['research']['path_done'] == count


@pytest.mark.parametrize('invalid', [names(5001), ['tech-1', 'tech-1']])
def test_invalid_research_does_not_replace_coherent_state(monkeypatch, invalid):
    backend, native, payload, calls = setup(monkeypatch)
    payload['factory']['researched'] = ['tech-prior']
    payload['targets'] = {'iron-ore': {'name': 'iron-ore', 'surface_index': 1,
                                      'position': {'x': 6, 'y': 8}}}
    prior = backend.observe()
    identity, tick = native._coherent_identity, native._coherent_tick
    resources = copy.deepcopy(backend._resources)
    payload['factory']['researched'] = invalid
    payload['targets'] = []

    with pytest.raises(ValueError, match='Invalid atomic research state'):
        backend.observe()

    assert len(calls) == 2
    assert (native._coherent_identity, native._coherent_tick) == (identity, tick)
    assert backend._resources == resources
    assert prior.researched == prior.factory['researched'] == ['tech-prior']
