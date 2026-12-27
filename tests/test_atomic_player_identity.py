"""Player identity binding on the negotiated fake-transport observation path."""
import copy

import pytest

from test_atomic_observation import setup


def runtime(payload):
    return payload['factory']['acceptance_runtime']


def populated(payload):
    payload['bootstrap']['placed_entities'] = ['burner-mining-drill']
    payload['bootstrap']['drill'] = {
        'name': 'burner-mining-drill', 'unit_number': 51,
        'position': {'x': 0, 'y': 0}, 'drop_position': {'x': 2, 'y': 0},
        'status': 'working', 'fuel': {'coal': 3},
    }
    payload['targets'] = {'iron-ore': {'name': 'iron-ore', 'surface_index': 1,
                                       'position': {'x': 6, 'y': 8}}}


def test_legacy_transition_repeated_binding_and_recovery(monkeypatch):
    backend, native, payload, calls = setup(monkeypatch)
    populated(payload)
    previous = backend.observe()
    backend.observe()  # Legacy observations remain compatible before binding.
    runtime(payload)['player_index'] = 7
    previous = backend.observe()
    assert native._coherent_identity == ('atomic-fixture', 17, 1, 2)
    assert native._coherent_player_index == 7
    backend.observe()
    previous_copy = copy.deepcopy(previous)
    resources = copy.deepcopy(backend._resources)
    drill = copy.deepcopy(backend._drill)
    for value in (8, None):
        if value is None:
            del runtime(payload)['player_index']
        else:
            runtime(payload)['player_index'] = value
        payload['targets'] = []
        payload['bootstrap']['drill']['fuel']['coal'] = 9
        with pytest.raises(ValueError, match='player'):
            backend.observe()
        assert previous == previous_copy
        assert backend._resources == resources and backend._drill == drill
        assert native._coherent_player_index == 7
    runtime(payload)['player_index'] = 7
    assert backend.observe().drill_fuel == 9
    assert len(calls) == 7
    assert all(call.count('observation_snapshot_v2(') == 1 for call in calls)


@pytest.mark.parametrize('value', [True, False, 1.5, 1.0, 0, -1, 2**53, None, '1'])
def test_invalid_player_index_rejected_without_binding_or_cache_changes(monkeypatch, value):
    backend, native, payload, calls = setup(monkeypatch)
    populated(payload)
    previous = backend.observe()
    prior = copy.deepcopy(previous)
    resources, drill = copy.deepcopy(backend._resources), copy.deepcopy(backend._drill)
    runtime(payload)['player_index'] = value
    with pytest.raises(ValueError, match='player'):
        backend.observe()
    assert getattr(native, '_coherent_player_index', None) is None
    assert previous == prior and backend._resources == resources and backend._drill == drill
    assert len(calls) == 2


def test_binding_only_after_late_validation_and_boundary_values(monkeypatch):
    backend, native, payload, calls = setup(monkeypatch)
    populated(payload)
    previous = backend.observe()
    prior = copy.deepcopy(previous)
    resources, drill = copy.deepcopy(backend._resources), copy.deepcopy(backend._drill)
    runtime(payload)['player_index'] = 2**53 - 1
    payload['cache']['misses'] = 4
    with pytest.raises(ValueError, match='discovery diagnostics'):
        backend.observe()
    assert getattr(native, '_coherent_player_index', None) is None
    assert previous == prior and backend._resources == resources and backend._drill == drill
    payload['cache']['misses'] = 5
    runtime(payload)['player_index'] = 1
    backend.observe()
    assert native._coherent_player_index == 1
    assert len(calls) == 3


def test_maximum_player_index_is_accepted(monkeypatch):
    backend, native, payload, calls = setup(monkeypatch)
    runtime(payload)['player_index'] = 2**53 - 1
    backend.observe()
    backend.observe()
    assert native._coherent_player_index == 2**53 - 1
    assert len(calls) == 2
