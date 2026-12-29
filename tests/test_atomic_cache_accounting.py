"""Cache accounting must agree with raw discovery targets."""
import copy
import json
import sys
from types import SimpleNamespace as NS

import pytest

from jev_factorio.backends.fle import FleBackend
from jev_factorio.backends.observed_factory import ObservedFactory


def envelope():
    return {
        'schema': 2, 'tick': 10, 'session_id': 'atomic-cache-fixture',
        'actor_unit': 17, 'surface_index': 1, 'force_index': 2,
        'position': {'x': 3, 'y': 4}, 'inventory': {'coal': 8},
        'controls': {'tick': 10, 'position': {'x': 3, 'y': 4}, 'status': 'idle',
                     'walking': False, 'mining': False, 'movement_started': False,
                     'path_requests': 0, 'gained': 0},
        'factory': {'tick': 10, 'entities': [], 'receipts': [], 'researched': [],
                    'rockets_launched': 0, 'rocket_baseline': 0,
                    'player_bound': True, 'player_connected': True,
                    'acceptance_runtime': {'schema': 1, 'session_id': 'atomic-cache-fixture',
                        'actor_unit': 17, 'surface_index': 1, 'force_index': 2,
                        'speed': 1, 'tick_paused': False}},
        'bootstrap': {'placed_entities': [], 'drill': False, 'output_connected': False,
                      'iron_ore_collected': 0, 'query_limit': 129},
        'targets': [], 'anchors': [], 'cache': {'hits': 0, 'misses': 5},
        'anchor_diagnostics': {
            'oil': {'radius': 1024, 'saturated': False},
            'water': {'radius': 256, 'saturated': False},
            'selection': 'bounded_witness_not_global_nearest'},
        'bounds': {'anchor_radius': 1024, 'water_radius': 256,
                   'oil_query_radii': [256, 512, 1024], 'anchor_limit': 129,
                   'bootstrap_radius': 1000, 'bootstrap_limit': 129,
                   'bootstrap_output_radius': .75, 'bootstrap_output_limit': 2},
    }


def setup(monkeypatch):
    monkeypatch.setitem(sys.modules, 'fle.env', NS(
        Position=lambda **kw: NS(**kw),
        Prototype=NS(BurnerMiningDrill='drill', WoodenChest='chest')))
    payload = envelope()
    calls = []

    class Tools:
        def __getattr__(self, name):
            raise AssertionError(f'Unexpected fallback helper: {name}')

    class Client:
        def send_command(self, command):
            calls.append(command)
            return 'JEV_SNAPSHOT|' + json.dumps(copy.deepcopy(payload))

    backend = FleBackend()
    backend.consolidated_observations = True
    backend._instance = NS(namespace=Tools(), rcon_client=Client())
    backend._fair = NS(call=lambda *args: (_ for _ in ()).throw(
        AssertionError('Unexpected fallback fair helper')))
    native = ObservedFactory.__new__(ObservedFactory)
    native.backend = backend
    native.catalog = NS(version='2.0.77', machines={})
    native._discovery_epoch = 0
    native.coherent_observation_version = 2
    backend._factory = native
    return backend, native, payload, calls


def target(item, x):
    return {'name': item, 'surface_index': 1, 'position': {'x': x, 'y': 0}}


@pytest.mark.parametrize(('hits', 'misses', 'targets'), [
    (0, 5, {}),
    (0, 5, {'iron-ore': target('iron-ore', 1)}),
    (2, 3, {'iron-ore': target('iron-ore', 1),
            'copper-ore': target('copper-ore', 2)}),
    (5, 0, {item: target(item, index) for index, item in enumerate(
        ('wood', 'coal', 'iron-ore', 'copper-ore', 'stone'), 1)}),
])
def test_valid_cache_accounting(monkeypatch, hits, misses, targets):
    backend, _, payload, calls = setup(monkeypatch)
    payload['cache'] = {'hits': hits, 'misses': misses}
    payload['targets'] = targets
    state = backend.observe()
    assert len(calls) == 1
    assert state.tick == 10
    assert set(state.nearby_resources) == set(targets)


def test_rejects_hits_without_raw_targets_without_publishing_and_recovers(monkeypatch):
    backend, native, payload, calls = setup(monkeypatch)
    payload['targets'] = {'iron-ore': target('iron-ore', 1)}
    payload['cache'] = {'hits': 0, 'misses': 5}
    first = backend.observe()
    old_resources = dict(backend._resources)
    old_targets = copy.deepcopy(first.factory['fair_resource_targets'])
    old_identity = native._coherent_identity
    old_tick = native._coherent_tick

    payload['tick'] = 11
    payload['controls']['tick'] = 11
    payload['factory']['tick'] = 11
    payload['cache'] = {'hits': 2, 'misses': 3}
    payload['targets'] = {'iron-ore': target('iron-ore', 2)}
    with pytest.raises(ValueError, match='cache|discovery'):
        backend.observe()
    assert backend._resources == old_resources
    assert first.factory['fair_resource_targets'] == old_targets
    assert native._coherent_identity == old_identity
    assert native._coherent_tick == old_tick
    assert first.tick == 10
    assert len(calls) == 2

    payload['cache'] = {'hits': 1, 'misses': 4}
    payload['targets'] = {'iron-ore': target('iron-ore', 3)}
    recovered = backend.observe()
    assert recovered.tick == 11
    assert native._coherent_identity == old_identity
    assert native._coherent_tick == 11
    assert len(calls) == 3


def test_anchors_do_not_count_as_raw_cache_hit_targets(monkeypatch):
    backend, _, payload, calls = setup(monkeypatch)
    payload['cache'] = {'hits': 1, 'misses': 4}
    payload['anchors'] = {
        'water': {'name': 'water', 'surface_index': 1,
                  'position': {'x': 4, 'y': 4}},
        'crude-oil': {'name': 'crude-oil', 'surface_index': 1,
                      'position': {'x': 5, 'y': 4}},
    }
    with pytest.raises(ValueError, match='cache|discovery'):
        backend.observe()
    assert len(calls) == 1
