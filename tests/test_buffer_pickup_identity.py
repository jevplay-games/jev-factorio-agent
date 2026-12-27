"""Commissioning evidence must identify the chest used for collection."""
from copy import deepcopy

import pytest

from jev_factorio.output_buffers import flow_complete, permits, sources
from jev_factorio.planning.output_buffers import OutputBufferPlanner
from test_buffer_component_demand import captured


def stocked_cells():
    state, catalog, loop = captured('native-v36-capital-hold.json')
    rows = state.factory['output_buffers']['sources']
    iron = rows['recipe:iron-plate']
    entities = state.factory['entities']
    iron['flow']['last_tick'] = state.tick - 1
    entities[iron['parts']['inserter']['role']]['fuel']['coal'] = 1
    entities[iron['chest_role']]['output']['iron-plate'] = 10
    copper = deepcopy(iron)
    copper.update(source='recipe:copper-plate', source_unit=8001, item='copper-plate',
                  layout='copper-layout', chest_role='copper-chest')
    copper['flow'].update(source_unit=8001, layout='copper-layout')
    copper['parts']['chest'].update(role='copper-chest', unit_number=8002, receipt='copper-chest-receipt')
    copper['parts']['inserter'].update(role='copper-arm', unit_number=8003, receipt='copper-arm-receipt')
    entities['recipe:copper-plate'] = deepcopy(entities[iron['source']])
    entities['recipe:copper-plate']['unit_number'] = 8001
    entities['copper-chest'] = deepcopy(entities[iron['chest_role']])
    entities['copper-chest'].update(unit_number=8002, output={'iron-plate': 10, 'copper-plate': 10})
    entities['copper-arm'] = deepcopy(entities[iron['parts']['inserter']['role']])
    entities['copper-arm']['unit_number'] = 8003
    rows[copper['source']] = copper
    return state, catalog, loop, iron, copper


def test_commissioned_low_fuel_and_historical_flow_allow_owned_pickup():
    state, catalog, _, iron, _ = stocked_cells()
    plan = OutputBufferPlanner(catalog, state, 'rocket_launch')._ready_buffer_output('iron-plate', 19)
    assert flow_complete(iron['source'], iron['layout'], state)
    assert plan.steps[0].action == 'factory_extract'
    assert plan.steps[0].parameters['role'] == iron['chest_role']
    assert permits('factory_extract', {'role': iron['chest_role']}, state)
    state.tick += 300
    state.factory['output_buffers']['tick'] = state.tick
    assert flow_complete(iron['source'], iron['layout'], state)
    assert permits('factory_extract', {'role': iron['chest_role']}, state)


def test_redirected_chest_cannot_supply_plan_or_extraction_permission():
    state, catalog, loop, iron, copper = stocked_cells()
    iron['chest_role'] = copper['chest_role']
    before = deepcopy(state)
    with pytest.raises(ValueError):
        OutputBufferPlanner(catalog, state, 'rocket_launch')._ready_buffer_output('iron-plate', 19)
    assert not permits('factory_extract', {'role': copper['chest_role']}, state)
    assert not permits('factory_extract', {'role': iron['parts']['chest']['role']}, state)
    assert state == before
    assert loop.backend.calls == []


@pytest.mark.parametrize('mutation', ['source', 'item', 'chest_role'])
def test_paid_row_requires_consistent_role_and_product(mutation):
    state, _, _, iron, _ = stocked_cells()
    iron[mutation] = {'source': 'recipe:copper-plate', 'item': 'copper-plate',
                      'chest_role': 'copper-chest'}[mutation]
    with pytest.raises(ValueError):
        sources(state)
    assert not flow_complete('recipe:iron-plate', iron['layout'], state)
    assert not permits('factory_extract', {'role': 'copper-chest'}, state)


@pytest.mark.parametrize('part', ['source', 'chest', 'inserter'])
@pytest.mark.parametrize('value', [True, 1.0, 0, -1])
def test_live_unit_identities_are_exact_positive_integers(part, value):
    state, _, _, iron, _ = stocked_cells()
    if part == 'source':
        iron['source_unit'] = 1
        iron['flow']['source_unit'] = 1
        role = iron['source']
    else:
        iron['parts'][part]['unit_number'] = 1
        role = iron['parts'][part]['role']
    state.factory['entities'][role]['unit_number'] = value
    assert not flow_complete(iron['source'], iron['layout'], state)
    assert not permits('factory_extract', {'role': iron['chest_role']}, state)


def test_unpaid_proposal_and_growth_roles_remain_supported():
    state, _, _, iron, copper = stocked_cells()
    iron['parts'] = {}
    iron['state'] = 'proposed'
    iron['chest_role'] = 'future-chest'
    state.factory['successors'] = {}
    rows = state.factory['output_buffers']['sources']
    del rows[copper['source']]
    copper['source'] = 'growth:copper-plate'
    rows[copper['source']] = copper
    state.factory['entities'][copper['source']] = state.factory['entities']['recipe:copper-plate']
    assert sources(state)['recipe:iron-plate'] == iron
    assert flow_complete(copper['source'], copper['layout'], state)


def test_malformed_chest_is_not_an_unpaid_proposal():
    state, _, _, iron, _ = stocked_cells()
    iron['parts']['chest'] = None
    with pytest.raises(ValueError):
        sources(state)
    assert not permits('factory_extract', {'role': iron['chest_role']}, state)


@pytest.mark.parametrize(('state_name', 'keep_inserter'), [
    ('ready', True), ('ready', False), ('building', True), ('proposed', True),
])
def test_missing_chest_rejects_ready_or_inserter_rows(state_name, keep_inserter):
    state, _, _, iron, _ = stocked_cells()
    del iron['parts']['chest']
    if not keep_inserter:
        del iron['parts']['inserter']
    iron['state'] = state_name
    with pytest.raises(ValueError):
        sources(state)
    assert not permits('factory_extract', {'role': iron['chest_role']}, state)
