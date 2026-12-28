"""Offline boundary between optional boiler reserve and lab refill work."""
import math

import pytest

from jev_factorio.planning.ready_work import ReadyWorkPlanner
from jev_factorio.planning.scheduling import (
    RAW_TICKS_PER_ITEM, SAFETY_TICKS, SERVICE_TICKS, TRAVEL_TICKS_PER_TILE,
    research_schedule,
)
from test_boiler_fuel_service import boiler_state, observe_boiler_depletion
from test_factory import recipe


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('offset', [-1, 0, 1])
def test_boiler_reserve_respects_earliest_outstanding_science_deadline(reverse, offset):
    state, data = boiler_state(fuel=1)
    state.factory['research'] = ''
    observe_boiler_depletion(state)
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    baseline = planner._fuel('utility:boiler', ())
    service = baseline.materials['fuel_service']
    reserve = service['reserve']
    assert service['combined_deficit'] == 4
    assert reserve > 0
    assert state.factory['inventory_insertable']['coal'] >= 4 + reserve
    assert baseline.steps[0].action == 'factory_gather'
    assert baseline.steps[0].parameters['quantity'] == 4 + reserve
    assert service['reserve_basis'].startswith('observed_inventory_depletion_proxy')

    # Compute the route and mining costs independently of planner diagnostics.
    origin = state.player_position
    coal = state.factory['fair_resource_targets']['coal']['position']
    boiler = state.factory['entities']['utility:boiler']['position']
    points = [origin, (coal['x'], coal['y']), (boiler['x'], boiler['y'])]
    distance = sum(abs(a[0] - b[0]) + abs(a[1] - b[1])
                   for a, b in zip(points, points[1:]))
    cost = math.ceil(distance * TRAVEL_TICKS_PER_TILE) + SERVICE_TICKS
    cost += (4 + reserve) * RAW_TICKS_PER_ITEM
    assert service['lead_ticks_estimate'] == cost

    ingredients = [
        {'name': 'early-pack', 'amount': 1},
        {'name': 'late-pack', 'amount': 1},
        {'name': 'full-pack', 'amount': 10},
    ]
    if reverse:
        ingredients.reverse()
    data.technologies['deadline-study'] = {
        'count': 100, 'energy_ticks': 1000, 'ingredients': ingredients, 'effects': [],
    }
    for item in ('early-pack', 'late-pack', 'full-pack'):
        data.recipes[item] = recipe(item, {'iron-ore': 1})
        state.inventory[item] = 20
    state._lead_time_supply = False
    state.factory['research'] = 'deadline-study'
    state.factory['research_progress'] = 0
    state.factory['entities']['utility:lab']['input'] = {
        'early-pack': 10, 'late-pack': 12, 'full-pack': 20,
    }
    rows = {row['item']: row for row in research_schedule(state, data)}
    lead = rows['early-pack']['lead_ticks']
    assert lead is not None
    # Fractional margin keeps floor rounding unambiguous at each integer tick.
    data.technologies['deadline-study']['energy_ticks'] = (
        cost + offset + lead + SAFETY_TICKS + 0.25) / 10
    rows = {row['item']: row for row in research_schedule(state, data)}
    assert rows['early-pack']['amount'] > 0 and rows['late-pack']['amount'] > 0
    assert rows['full-pack']['amount'] == 0
    assert rows['full-pack']['deadline_tick'] < rows['early-pack']['deadline_tick']
    assert rows['early-pack']['deadline_tick'] == state.tick + cost + offset
    assert rows['late-pack']['deadline_tick'] > rows['early-pack']['deadline_tick']

    plan = ReadyWorkPlanner(data, state, 'rocket_launch')._fuel('utility:boiler', ())
    result = plan.materials['fuel_service']
    assert result['combined_deficit'] == 4
    assert plan.steps[0].action == 'factory_gather'
    if offset > 0:
        assert result['reserve'] == reserve
        assert plan.steps[0].parameters['quantity'] == 4 + reserve
        assert result['reserve_basis'].startswith('observed_inventory_depletion_proxy')
    else:
        assert result['reserve'] == 0
        assert plan.steps[0].parameters['quantity'] == 4
        assert result['reserve_basis'] == 'science_or_power_deadline_defers_optional_reserve'
