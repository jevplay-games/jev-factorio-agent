import pytest

from coal_supply_fixtures import full
from jev_factorio import coal_supply as coal, solid_routes as solid
from jev_factorio.factory_contract import satisfied


def network_effect(state):
    return satisfied('coal_network_flow', '', 0, {}, state, action='factory_wait')


def branch(state):
    row = state.factory['coal_supply']['sources']['alpha']
    route = state.factory['solid_routes']['routes'][row['route']]
    return row, route


def test_both_complete_branches_satisfy_network_effect():
    state = full()
    assert coal.flow_complete(state)
    assert network_effect(state)


@pytest.mark.parametrize('change', [
    'missing_route_flow', 'ordinary_fuel_method', 'different_route_identity',
    'incomplete_topology', 'route_not_ready', 'mismatched_samples',
])
def test_one_branch_without_matching_ready_route_denies_network_effect(change):
    state = full()
    row, route = branch(state)
    if change == 'missing_route_flow':
        route['flow'] = {}
    elif change == 'ordinary_fuel_method':
        route['flow']['method'] = 'exclusive_fuel_lower_bound'
    elif change == 'different_route_identity':
        row['route'] = 'different-route'
    elif change == 'incomplete_topology':
        route['topology'] = False
        route['state'] = 'building'
    elif change == 'route_not_ready':
        route['state'] = 'building'
    else:
        route['flow']['positive_samples'] += 1
    assert not coal.flow_complete(state)
    assert not network_effect(state)


@pytest.mark.parametrize('condition', ['depleted', 'backpressure'])
def test_recent_positive_flow_remains_valid_during_depletion_or_backpressure(condition):
    state = full()
    row, _ = branch(state)
    if condition == 'depleted':
        row.update(state='depleted', remaining=0, reason='depleted')
    else:
        row['reason'] = 'backpressure'
    assert coal.flow_complete(state)
    assert network_effect(state)


@pytest.mark.parametrize('last_positive_tick', [2, 3])
def test_old_positive_samples_do_not_satisfy_network_effect(last_positive_tick):
    state = full()
    row, route = branch(state)
    for flow in (row['flow'], route['flow']):
        flow['first_tick'] = 0
        # Three samples need three distinct ticks, including the baseline at most once.
        flow['last_positive_tick'] = last_positive_tick
        flow['last_tick'] = state.tick + 601
    state.tick += 601
    state.factory['coal_supply']['tick'] = state.tick
    state.factory['solid_routes']['tick'] = state.tick
    # Keep the other branch current so only alpha's old sample causes refusal.
    other = state.factory['coal_supply']['sources']['beta']
    other_route = state.factory['solid_routes']['routes'][other['route']]
    for flow in (other['flow'], other_route['flow']):
        flow['last_tick'] = state.tick
        flow['last_positive_tick'] = state.tick
    assert len(coal.sources(state)) == len(solid.routes(state)) == 2
    assert coal.binds_solid_flow(route, state)
    assert coal.binds_solid_flow(other_route, state)
    assert not coal.flow_complete(state)
    assert not network_effect(state)
