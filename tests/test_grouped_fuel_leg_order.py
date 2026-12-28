"""Grouped service bounds consecutive Manhattan legs, not just primary distance."""
from copy import deepcopy

import pytest

from jev_factorio.planning.fuel_service import service_plan
from jev_factorio.planning.input_routes import InputRoutePlanner
from test_grouped_fuel_service import due_scenario


PRIMARY = 'input:inserter'
NEAR = 'optional:z'
FAR = 'optional:a'


def scenario(near_x, far_x, reverse_sources=False):
    state, data = due_scenario()
    entities = state.factory['entities']
    entities[PRIMARY]['position'] = {'x': 0, 'y': 0}
    # This direct policy fixture exercises geometry, not route topology validation.
    route = state.factory['input_routes']['sources']['recipe:iron-plate']
    route['parts']['drill']['role'] = PRIMARY
    template = deepcopy(entities['out:arm'])
    for role, unit, x in ((NEAR, 1001, near_x), (FAR, 1002, far_x)):
        entities[role] = deepcopy(template)
        entities[role].update(unit_number=unit, position={'x': x, 'y': 0}, fuel={'coal': 1})
    output = next(iter(state.factory['output_buffers']['sources'].values()))
    sources = []
    # Source sorting encounters NEAR before FAR; role sorting must break ties.
    for name, role in (('a-source', NEAR), ('z-source', FAR)):
        row = deepcopy(output)
        row['parts']['inserter']['role'] = role
        sources.append((name, row))
    if reverse_sources:
        sources.reverse()
    state.factory['output_buffers']['sources'] = dict(sources)
    state.factory['inventory_insertable'] = {'coal': 50}
    return state, data


def plan_for(state, data):
    planner = InputRoutePlanner(data, state, 'rocket_launch')
    planner.demands['iron-plate'] = 10
    return service_plan(planner, PRIMARY, 'recipe:iron-plate', (), planner._acquire)


def assert_plan(plan, roles, deferred, deficit):
    policy = plan.materials['fuel_service']
    assert [row['role'] for row in policy['consumers']] == roles
    assert policy['deferred'] == deferred
    assert policy['combined_deficit'] == deficit
    assert policy['reserve'] == 0
    assert policy['acquisition_target'] == deficit
    assert plan.steps[0].action == 'factory_gather'
    assert plan.steps[0].parameters['quantity'] == deficit


@pytest.mark.parametrize('far_x,roles,deferred,deficit', [
    (-34, [PRIMARY, NEAR, FAR], {}, 12),
    (-35, [PRIMARY, NEAR], {'service_time_budget': 1}, 8),
])
def test_limit_applies_to_leg_from_previous_optional(far_x, roles, deferred, deficit):
    # Both optional burners are within 64 of the primary; their mutual leg is
    # 64 or 65. The admitted travel time is far below the 7,200-tick budget.
    state, data = scenario(30, far_x)
    assert_plan(plan_for(state, data), roles, deferred, deficit)


def test_new_observed_position_replans_the_next_leg():
    state, data = scenario(30, -35)
    assert_plan(plan_for(state, data), [PRIMARY, NEAR], {'service_time_budget': 1}, 8)
    observed = deepcopy(state)
    observed.tick += 1
    for key in ('input_routes', 'output_buffers'):
        observed.factory[key]['tick'] = observed.tick
    observed.factory['entities'][FAR]['position']['x'] = -34
    plan = plan_for(observed, data)
    assert plan.materials['fuel_service']['observed_tick'] == observed.tick
    assert_plan(plan, [PRIMARY, NEAR, FAR], {}, 12)


@pytest.mark.parametrize('reverse_sources', [False, True])
def test_equal_distance_uses_role_tie_break_independent_of_source_order(reverse_sources):
    state, data = scenario(30, -30, reverse_sources=reverse_sources)
    assert_plan(plan_for(state, data), [PRIMARY, FAR, NEAR], {}, 12)
