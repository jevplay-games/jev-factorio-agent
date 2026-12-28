"""Cross-field bootstrap validation against the fake atomic transport."""
import copy

import pytest

from jev_factorio.backends.atomic_observation import observe_atomic
from jev_factorio.state import GameSnapshot
from jev_factorio.observation import ObservationProfile
from test_atomic_observation import setup


DRILL = {
    'name': 'burner-mining-drill', 'unit_number': 51,
    'position': {'x': 0, 'y': 0}, 'drop_position': {'x': 2, 'y': 0},
    'status': 'working', 'fuel': {'coal': 3},
}


def bootstrap(placed, drill=False, connected=False, ore=0):
    return {'query_limit': 129, 'placed_entities': placed, 'drill': drill,
            'output_connected': connected, 'iron_ore_collected': ore}


@pytest.mark.parametrize('bad,previous', [
    (bootstrap(['burner-mining-drill', 'wooden-chest']), bootstrap([])),
    (bootstrap(['burner-mining-drill', 'wooden-chest'], DRILL, False, 5),
     bootstrap(['burner-mining-drill', 'wooden-chest'], DRILL, True, 2)),
    (bootstrap([{'unexpected': 'container'}]), bootstrap([])),
    (bootstrap([['wooden-chest']]), bootstrap([])),
])
def test_rejection_preserves_previous_and_supplied_state(monkeypatch, bad, previous):
    backend, native, payload, calls = setup(monkeypatch)
    payload['bootstrap'] = copy.deepcopy(previous)
    payload['targets'] = {'iron-ore': {'name': 'iron-ore', 'surface_index': 1,
                                       'position': {'x': 6, 'y': 8}}}
    backend._observation_profile = ObservationProfile()
    supplied = GameSnapshot()
    observe_atomic(native, supplied)
    prior_snapshot = copy.deepcopy(supplied)
    prior_drill = backend._drill
    prior_resources = copy.deepcopy(backend._resources)
    prior_identity, prior_tick, prior_pin = (native._coherent_identity,
                                            native._coherent_tick, native._coherent_drill)
    prior_cache = copy.deepcopy(backend._observation_profile.cache)
    payload['bootstrap'] = copy.deepcopy(bad)
    payload['tick'] = payload['controls']['tick'] = payload['factory']['tick'] = 11
    payload['targets'] = []
    with pytest.raises(ValueError, match='[Aa]tomic bootstrap'):
        observe_atomic(native, supplied)
    assert supplied == prior_snapshot
    assert backend._drill is prior_drill
    assert backend._resources == prior_resources
    assert (native._coherent_identity, native._coherent_tick, native._coherent_drill) == (
        prior_identity, prior_tick, prior_pin)
    assert backend._observation_profile.cache == prior_cache
    assert len(calls) == 2


@pytest.mark.parametrize('site', [
    bootstrap([]),
    bootstrap(['wooden-chest']),
    bootstrap(['burner-mining-drill'], DRILL),
    bootstrap(['burner-mining-drill', 'wooden-chest'], DRILL, True),
    bootstrap(['burner-mining-drill', 'burner-mining-drill', 'wooden-chest',
               'wooden-chest'], DRILL, True, 3),
])
def test_coherent_bootstrap_sites_are_accepted(monkeypatch, site):
    backend, native, payload, calls = setup(monkeypatch)
    payload['bootstrap'] = copy.deepcopy(site)
    state = backend.observe()
    assert state.placed_entities == site['placed_entities']
    assert state.drill_output_connected == site['output_connected']
    assert state.iron_ore_collected == site['iron_ore_collected']
    assert len(calls) == 1
