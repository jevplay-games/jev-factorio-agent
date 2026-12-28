"""Strict downstream payback at the handling and service boundaries."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as contract
from jev_factorio.planning import solid_investment as policy
from solid_routes_fixtures import ROUTE, SOURCE, row
from test_solid_investment import offers, scenario, service_history


def margin_scenario(extract_ticks=1075, stock=30):
    state, catalog = scenario()
    state.factory['entities'][SOURCE]['output']['iron-gear-wheel'] = stock
    catalog.stack_sizes['iron-gear-wheel'] = 10
    # Each kit recipe already has one second of energy. Set it explicitly,
    # including all recursive ingredients, so the test controls the price.
    for name in ('inserter', 'transport-belt', 'iron-gear-wheel',
                 'electronic-circuit', 'copper-cable', 'iron-plate', 'copper-plate'):
        catalog.recipes[name]['energy'] = 1
    history = service_history(state, ticks=1076)
    for attempt in history:
        duration = extract_ticks if attempt['action'] == 'factory_extract' else 1075
        attempt['finished_tick'] = attempt['started_tick'] + duration
    return state, catalog, history


def assert_costs(value, *, units, trips, trip_ticks):
    # Two inserters and two belts expand to 4 gears, 2 circuits, 6 cables,
    # 14 iron plates and 6 copper plates: 36 one-second recipe batches.
    # Four placements plus the final service allowance cost 5 * 2 * 300.
    expected_craft = (2 + 2 + 4 + 2 + 6 + 14 + 6) * 60
    expected_build = expected_craft + 5 * 2 * 300
    assert expected_build == 5160
    assert value['remaining_kit'] == {'inserter': 2, 'transport-belt': 2}
    assert value['kit_cost_basis'] == 'catalog_energy_plus_estimated_construction_service'
    assert value['build_game_ticks_estimate'] == expected_build
    assert value['valued_units'] == units
    assert value['manual_trips_estimate'] == trips
    assert value['service_game_ticks'] == trip_ticks
    assert value['service_basis'] == 'verified_attempt_game_ticks'
    assert value['service_samples'] == {'factory_extract': 3, 'factory_insert': 3}
    assert value['manual_game_ticks_estimate'] == trips * trip_ticks
    assert value['cost_margin'] == 1.25
    assert value['flow_proven'] is False


@pytest.mark.parametrize('extract_ticks,eligible', [(1074, False), (1075, False), (1076, True)])
def test_strict_margin_at_adjacent_attainable_service_costs(extract_ticks, eligible):
    state, catalog, history = margin_scenario(extract_ticks)
    before = deepcopy(state)
    assert state.inventory['inserter'] == 2 and state.inventory['transport-belt'] == 2
    demand, reason = policy.requirements(state, catalog)
    assert reason == 'current_research_recipe_bill'
    assert demand['automation-science-pack']['iron-gear-wheel'] == 120
    value = policy.offer_value(row(state), state, catalog, demand, history)
    assert_costs(value, units=30, trips=3, trip_ticks=extract_ticks + 1075)
    # Fixed three batches permit manual totals 6447, 6450 and 6453 ticks.
    assert value['manual_game_ticks_estimate'] - 6450 == 3 * (extract_ticks - 1075)
    assert value['eligible'] is eligible
    assert value['reason'] == ('bounded_payback' if eligible else 'manual_service_cheaper')
    plans, diagnostics = offers(state, catalog, history)
    assert diagnostics['routes'][ROUTE] == value
    assert len(plans) == int(eligible)
    if eligible:
        assert plans[0].materials[policy.MARKER]['flow_proven'] is False
        assert plans[0].steps[0].action == contract.COMMAND
    assert not contract.flow_complete(ROUTE, row(state)['layout'], state)
    assert state == before


def test_one_extra_unit_crosses_handling_batch_boundary():
    state, catalog, history = margin_scenario(stock=31)
    demand, _ = policy.requirements(state, catalog)
    value = policy.offer_value(row(state), state, catalog, demand, history)
    assert_costs(value, units=31, trips=4, trip_ticks=2150)
    assert value['manual_game_ticks_estimate'] == 8600 > 6450
    assert value['eligible'] is True
    plans, diagnostics = offers(state, catalog, history)
    assert len(plans) == 1
    assert diagnostics['routes'][ROUTE] == value
    assert plans[0].materials[policy.MARKER]['flow_proven'] is False
    assert not contract.flow_complete(ROUTE, row(state)['layout'], state)
