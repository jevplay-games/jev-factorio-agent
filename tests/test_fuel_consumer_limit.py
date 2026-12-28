"""Demanded route visits at the grouped service admission boundary."""
from copy import deepcopy

import pytest

from jev_factorio.planning.fuel_service import service_plan
from jev_factorio.planning.input_routes import InputRoutePlanner
from test_grouped_fuel_service import due_scenario


def scenario(count, reverse=False, coal=0):
    state, data = due_scenario(coal)
    entities = state.factory['entities']
    entities['input:inserter']['fuel_insertable'] = {'coal': 1}
    entities['input:drill']['fuel_insertable'] = {'coal': 1}
    entities['input:inserter']['position'] = {'x': 0, 'y': 0}
    entities['input:drill']['position'] = {'x': 1, 'y': 0}
    outputs = state.factory['output_buffers']['sources']
    routes = state.factory['input_routes']['sources']
    original_output = deepcopy(outputs['recipe:iron-plate'])
    original_route = deepcopy(routes['recipe:iron-plate'])
    indices = list(range(2, count))
    if reverse:
        indices.reverse()
    for i in indices:
        role = f'extra:{i:02d}'
        source = f'source:{i:02d}'
        entity = deepcopy(entities['input:drill'])
        entity['unit_number'] = 10000 + i
        entity['position'] = {'x': i, 'y': 0}
        entities[role] = entity
        output = deepcopy(original_output)
        output.update(item=f'item:{i:02d}', chest_role='missing')
        output['parts'] = {}
        outputs[source] = output
        route = deepcopy(original_route)
        route['parts'] = {'drill': {'role': role}}
        route['steps'] = [None]
        routes[source] = route
    planner = InputRoutePlanner(data, state, 'rocket_launch')
    planner.targets = {f'item:{i:02d}': 1 for i in range(2, count)}
    return state, planner


def plan(planner):
    def acquire(item, count, path):
        # This policy fixture deliberately exceeds the separately validated
        # output-buffer telemetry limit. Restore it for the real acquisition.
        outputs = planner.snapshot.factory['output_buffers']['sources']
        extra = {key: outputs.pop(key) for key in list(outputs) if key.startswith('source:')}
        try:
            return planner._acquire(item, count, path)
        finally:
            outputs.update(extra)
    return service_plan(planner, 'input:inserter', 'recipe:iron-plate', (), acquire)


@pytest.mark.parametrize('count', [16, 17])
@pytest.mark.parametrize('reverse', [False, True])
def test_boundary_admits_nearest_with_primary_first(count, reverse):
    state, planner = scenario(count, reverse)
    result = plan(planner)
    evidence = result.materials['fuel_service']
    assert evidence['consumer_count'] == min(count, 16)
    assert [row['role'] for row in evidence['consumers']] == (
        ['input:inserter', 'input:drill'] + [f'extra:{i:02d}' for i in range(2, min(count, 16))])
    assert evidence['combined_deficit'] == evidence['acquisition_target'] == min(count, 16)
    assert evidence['deferred'].get('consumer_limit', 0) == max(0, count - 16)
    assert result.steps[0].action == 'factory_gather'
    assert result.steps[0].parameters['quantity'] == min(count, 16)


def test_optional_failure_and_distance_are_deferred_before_limit():
    state, planner = scenario(18)
    state._planner_failure_budgets = {'factory:factory_insert:extra:02': 2}
    state.factory['entities']['extra:03']['position'] = {'x': 1000, 'y': 0}
    result = plan(planner)
    evidence = result.materials['fuel_service']
    assert evidence['consumer_count'] == 16
    assert evidence['deferred'] == {'plan_failure_budget': 1, 'service_leg_budget': 1}
    assert evidence['combined_deficit'] == result.steps[0].parameters['quantity'] == 16


def test_aliases_deduplicate_and_conflicts_still_reject_above_limit():
    state, planner = scenario(17)
    entities = state.factory['entities']
    entities['alias'] = deepcopy(entities['input:inserter'])
    route = state.factory['input_routes']['sources']['source:16']
    route['parts']['inserter'] = {'role': 'alias'}
    route['steps'].append(None)
    result = plan(planner)
    assert result.materials['fuel_service']['consumer_count'] == 16
    assert result.materials['fuel_service']['deferred']['consumer_limit'] == 1
    entities['alias']['fuel']['coal'] = 0
    with pytest.raises(ValueError, match='Aliased'):
        plan(planner)


@pytest.mark.parametrize('unavailable', ['failure', 'capacity', 'not_due'])
def test_unavailable_primary_never_authorizes_acquisition(unavailable):
    state, planner = scenario(17)
    primary = state.factory['entities']['input:inserter']
    if unavailable == 'failure':
        state._planner_failure_budgets = {'factory:factory_insert:input:inserter': 2}
    elif unavailable == 'capacity':
        primary['fuel_insertable'] = {'coal': 0}
    else:
        primary['fuel']['coal'] = 5
    with pytest.raises(ValueError, match='primary'):
        plan(planner)


def test_carried_coal_services_primary_first():
    state, planner = scenario(17, coal=2)
    result = plan(planner)
    assert result.steps[0].action == 'factory_insert'
    assert result.steps[0].parameters['role'] == 'input:inserter'
    assert result.steps[0].parameters['quantity'] == 1
    assert result.materials['fuel_service']['acquisition_target'] == 16


def test_omitted_consumer_does_not_contribute_burn_rate(monkeypatch):
    from jev_factorio.planning import fuel_history

    state, planner = scenario(17)
    seen = []

    def rate(snapshot, unit):
        seen.append(unit)
        return 0

    monkeypatch.setattr(fuel_history, 'estimated_rate', rate)
    result = plan(planner)
    assert len(seen) == 16 and 10016 not in seen
    assert result.materials['fuel_service']['reserve'] == 0
    assert result.steps[0].parameters['quantity'] == 16


def test_exhausted_primary_never_calls_acquire():
    state, planner = scenario(17)
    state._planner_failure_budgets = {'factory:factory_insert:input:inserter': 2}
    calls = []
    with pytest.raises(ValueError, match='primary.*budget'):
        service_plan(planner, 'input:inserter', 'recipe:iron-plate', (),
                     lambda *args: calls.append(args))
    assert calls == []
