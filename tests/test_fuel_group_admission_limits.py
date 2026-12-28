"""Synthetic service-plan admission bounds, without a native Factorio run."""
from copy import deepcopy

import pytest

from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.planning.fuel_service import service_plan
from jev_factorio.planning.input_routes import InputRoutePlanner
from test_grouped_fuel_service import due_scenario


PRIMARY = 'burner:00'


def grouped_routes(deficits, *, alias=False, reverse=False):
    """Clone commissioned route observations; each pair shares one demanded cell."""
    state, data = due_scenario()
    entities = state.factory['entities']
    routes = state.factory['input_routes']['sources']
    outputs = state.factory['output_buffers']['sources']
    route_template = deepcopy(routes['recipe:iron-plate'])
    output_template = deepcopy(outputs['recipe:iron-plate'])
    machine_templates = [deepcopy(entities['input:inserter']),
                         deepcopy(entities['input:drill'])]
    routes.clear()
    outputs.clear()
    roles = []
    # A stocked endpoint fills the second route part for an odd final count.
    entities['stocked'] = deepcopy(machine_templates[0])
    entities['stocked']['unit_number'] = 9000
    entities['stocked']['fuel']['coal'] = 5
    for offset in range(0, len(deficits), 2):
        name = f'recipe:generated-{offset // 2:02d}'
        route = deepcopy(route_template)
        output = deepcopy(output_template)
        route['source'] = output['source'] = name
        route['layout'] = f'route:{offset // 2}'
        route['flow']['layout'] = route['layout']
        for part_index, part in enumerate(('inserter', 'drill')):
            index = offset + part_index
            if index >= len(deficits):
                route['parts'][part]['role'] = 'stocked'
                continue
            role = f'burner:{index:02d}'
            machine = deepcopy(machine_templates[part_index])
            machine.update(unit_number=1000 + index, position={'x': 0, 'y': 0},
                           fuel={'coal': 0}, fuel_insertable={'coal': deficits[index]})
            entities[role] = machine
            route['parts'][part].update(role=role, unit_number=1000 + index)
            roles.append(role)
        routes[name] = route
        outputs[name] = output
    if alias:
        entities['alias:primary'] = deepcopy(entities[PRIMARY])
        name = 'recipe:alias'
        route = deepcopy(route_template)
        output = deepcopy(output_template)
        route['source'] = output['source'] = name
        route['parts']['inserter']['role'] = 'alias:primary'
        route['parts']['drill']['role'] = 'stocked'
        routes[name] = route
        outputs[name] = output
    state.factory['inventory_insertable'] = {'coal': 100}
    if reverse:
        for mapping in (entities, routes, outputs):
            rows = list(mapping.items())
            mapping.clear()
            mapping.update(reversed(rows))
    planner = InputRoutePlanner(data, state, 'rocket_launch')
    planner.demands = {'iron-plate': 10}
    return state, planner, roles


def plan_group(planner):
    # The larger synthetic mapping exceeds the separate output-buffer telemetry
    # limit. Use the real base raw-resource planner for the acquisition step.
    def acquire(item, amount, path):
        return FactoryPlanner._need(planner, item, amount, path)

    return service_plan(planner, PRIMARY, None, (), acquire)


def assert_group(plan, roles, deficit):
    fuel = plan.materials['fuel_service']
    admitted = fuel['consumers']
    assert admitted[0]['role'] == PRIMARY
    assert {row['role'] for row in admitted} == set(roles)
    assert fuel['consumer_count'] == len(roles)
    assert sum(row['deficit'] for row in admitted) == fuel['combined_deficit'] == deficit
    assert fuel['acquisition_target'] == deficit
    assert plan.steps[0].action == 'factory_gather'
    assert plan.steps[0].parameters['quantity'] == deficit
    return fuel


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('alias', [False, True])
def test_sixteen_distinct_units_are_admitted_with_primary_alias_deduplicated(reverse, alias):
    state, planner, roles = grouped_routes([1] * 16, alias=alias, reverse=reverse)
    plan = plan_group(planner)
    fuel = assert_group(plan, roles, 16)
    assert len({state.factory['entities'][row['role']]['unit_number']
                for row in fuel['consumers']}) == 16
    assert fuel['deferred'] == {}


@pytest.mark.parametrize('reverse', [False, True])
def test_seventeenth_distinct_due_unit_fails_closed_without_acquisition(reverse):
    state, planner, _ = grouped_routes([1] * 17, reverse=reverse)
    before = deepcopy(state)
    calls = []

    def acquire(*args):
        calls.append(args)
        raise AssertionError('Overlarge group must not acquire coal')

    with pytest.raises(ValueError, match='Fuel service group unavailable or over budget'):
        service_plan(planner, PRIMARY, None, (), acquire)
    assert calls == []
    assert state == before


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('extra', [False, True])
def test_fifty_coal_is_admitted_and_one_more_is_deferred(reverse, extra):
    deficits = [5] * 10 + ([1] if extra else [])
    _, planner, roles = grouped_routes(deficits, reverse=reverse)
    plan = plan_group(planner)
    fuel = assert_group(plan, roles[:10], 50)
    assert fuel['deferred'] == ({'acquisition_budget': 1} if extra else {})
