"""Legacy consolidated observations publish only complete validated views."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from test_campaign_observation import observation_fixture


def target(name, x):
    return {'name': name, 'position': {'x': x, 'y': 1}, 'surface_index': 1}


@pytest.mark.parametrize('corruption', ['late_target', 'second_counter', 'factory_field'])
def test_failed_read_preserves_previous_view_and_recovers(monkeypatch, corruption):
    factory, state, payload = observation_fixture(monkeypatch)
    calls = []
    from json import dumps
    factory.call = lambda *args: calls.append(args) or 'JEV_SNAPSHOT|' + dumps(payload)
    factory.backend._resources['unrelated'] = 'keep'
    state.nearby_resources['unrelated'] = 42
    def nearest(resource):
        if resource == 'water':
            return NS(x=3, y=4)
        raise ValueError('absent')
    factory.backend._tools.nearest = nearest
    payload['targets'] = {'wood': target('tree', 1), 'stone': target('stone', 2)}
    payload['cache'] = {'hits': 1, 'misses': 2}
    assert factory.observe(state) is state
    assert factory.backend._resources['unrelated'] == 'keep'
    assert state.nearby_resources['unrelated'] == 42
    assert 'water' in factory.backend._resources and 'crude-oil' not in factory.backend._resources
    assert state.factory['entities'] == {} and state.factory['receipts'] == {}

    previous_state = deepcopy(state)
    previous_resources = deepcopy(factory.backend._resources)
    previous_cache = dict(factory.backend._observation_profile.cache)
    good = deepcopy(payload)
    payload['factory']['tick'] = 11
    payload['factory']['researched'] = ['automation']
    payload['factory']['rockets_launched'] = 1
    payload['targets']['wood'] = target('tree', 7)
    if corruption == 'late_target':
        payload['targets']['stone']['position']['x'] = 'bad'
    elif corruption == 'second_counter':
        payload['cache']['misses'] = -1
    else:
        del payload['factory']['rocket_baseline']

    with pytest.raises((ValueError, KeyError)):
        factory.observe(state)
    assert state == previous_state
    assert factory.backend._resources == previous_resources
    assert factory.backend._observation_profile.cache == previous_cache

    payload.clear()
    payload.update(good)
    payload['factory']['tick'] = 12
    payload['factory']['researched'] = ['automation']
    payload['factory']['rockets_launched'] = 1
    payload['targets']['wood'] = target('tree', 7)
    assert factory.observe(state) is state
    assert state.tick == 12 and state.researched == ['automation']
    assert state.victory is True and state.victory_source == 'native:base-game-rocket-launch'
    assert factory.backend._resources['wood'].x == 7
    assert state.nearby_resources['unrelated'] == 42
    assert factory.backend._observation_profile.cache == {'hits': previous_cache['hits'] + 1,
                                                           'misses': previous_cache['misses'] + 2}
    assert len(calls) == 3
