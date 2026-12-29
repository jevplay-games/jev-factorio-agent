"""Raw discovery coordinates are bounded at the public backend boundary."""
import copy

import pytest

from test_atomic_observation import setup


def target(item, x, y):
    return {'name': 'tree-01' if item == 'wood' else item,
            'surface_index': 1, 'position': {'x': x, 'y': y}}


@pytest.mark.parametrize('radius,item,point', [
    (1, 'coal', (0, 0)), (1, 'iron-ore', (19, 25)),
    (1, 'wood', (-32, 0)), (2, 'stone', (-64, 0)),
    (32, 'copper-ore', (0, -1024)), (None, 'coal', (1024, 0)),
])
def test_raw_targets_inside_and_on_origin_bound(monkeypatch, radius, item, point):
    backend, _, payload, calls = setup(monkeypatch)
    if radius is not None:
        payload['factory']['exploration_radius'] = radius
    payload['position'] = payload['controls']['position'] = {'x': 9000, 'y': -9000}
    payload['targets'] = {item: target(item, *point)}
    state = backend.observe()
    assert (backend._resources[item].x, backend._resources[item].y) == point
    assert state.factory['fair_resource_targets'][item]['position'] == {'x': point[0], 'y': point[1]}
    assert len(calls) == 1


@pytest.mark.parametrize('radius,point', [
    (1, (32.01, 0)), (1, (-32.01, 0)), (1, (24, 24)),
    (2, (0, -64.01)), (32, (1024.01, 0)), (None, (-1024.01, 0)),
    (1, (10**400, 0)),
])
def test_rejected_refresh_preserves_resources_identity_and_tick(monkeypatch, radius, point):
    backend, native, payload, calls = setup(monkeypatch)
    if radius is not None:
        payload['factory']['exploration_radius'] = radius
    payload['targets'] = {'coal': target('coal', 1, 1)}
    first = backend.observe()
    old_resources = copy.deepcopy(backend._resources)
    old_identity, old_tick = native._coherent_identity, native._coherent_tick
    payload['tick'] = payload['controls']['tick'] = payload['factory']['tick'] = 11
    payload['targets'] = {'wood': target('wood', *point)}
    with pytest.raises(ValueError, match='[Aa]tomic'):
        backend.observe()
    assert backend._resources == old_resources
    assert (native._coherent_identity, native._coherent_tick) == (old_identity, old_tick)
    assert first.tick == 10 and first.factory['fair_resource_targets']['coal']['position'] == {'x': 1, 'y': 1}
    assert len(calls) == 2


@pytest.mark.parametrize('radius', [None, True, False, 0, -1, 33, 1.0, 1.5, '8', [], {}, 10**400])
def test_supplied_invalid_radius_is_rejected_even_without_targets(monkeypatch, radius):
    backend, _, payload, calls = setup(monkeypatch)
    payload['factory']['exploration_radius'] = radius
    with pytest.raises(ValueError, match='[Aa]tomic'):
        backend.observe()
    assert len(calls) == 1
