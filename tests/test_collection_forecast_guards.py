"""Collection waits require a supported, evidenced output forecast."""
from copy import deepcopy

import pytest

from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_ready_work import production_state


ROLE = 'recipe:iron-plate'
ITEM = 'iron-plate'


def setup_forecast():
    catalog, state = production_state(output=1, buffered=8)
    planner = ReadyWorkPlanner(catalog, state, 'rocket_launch')
    plan = planner._transfer(ROLE, ITEM, 1, extracting=True)
    return catalog, state, planner, plan


@pytest.mark.parametrize('change', [
    'duplicate_input', 'zero_input', 'negative_input', 'boolean_input', 'fluid_input',
    'empty_input', 'range_input', 'boolean_probability', 'chance_product', 'fluid_product',
    'duplicate_product', 'range_product', 'zero_product', 'missing_product',
    'not_crafting', 'missing_prototype', 'missing_fuel', 'missing_input',
    'bad_stock', 'missing_energy', 'infinite_duration', 'missing_electricity',
])
def test_unsupported_forecast_retains_original_extraction(change):
    catalog, state, planner, plan = setup_forecast()
    recipe = catalog.recipes[ITEM]
    machine = state.factory['entities'][ROLE]
    ingredient = recipe['ingredients'][0]
    product = recipe['products'][0]
    if change == 'duplicate_input':
        recipe['ingredients'].append(dict(ingredient))
    elif change == 'zero_input':
        ingredient['amount'] = 0
    elif change == 'negative_input':
        ingredient['amount'] = -1
    elif change == 'boolean_input':
        ingredient['amount'] = True
    elif change == 'fluid_input':
        ingredient['type'] = 'fluid'
    elif change == 'empty_input':
        recipe['ingredients'] = []
    elif change == 'range_input':
        ingredient['amount_max'] = 2
    elif change == 'boolean_probability':
        product['probability'] = True
    elif change == 'chance_product':
        product['probability'] = 0.5
    elif change == 'fluid_product':
        product['type'] = 'fluid'
    elif change == 'duplicate_product':
        recipe['products'].append({**product, 'probability': 0.5})
    elif change == 'range_product':
        product['amount_min'] = 1
    elif change == 'zero_product':
        product['amount'] = 0
    elif change == 'missing_product':
        recipe['products'] = []
    elif change == 'not_crafting':
        machine.pop('crafting')
    elif change == 'missing_prototype':
        catalog.machines.clear()
    elif change == 'missing_fuel':
        machine.pop('fuel')
    elif change == 'missing_input':
        machine.pop('input')
    elif change == 'bad_stock':
        machine['input']['iron-ore'] = True
    elif change == 'missing_energy':
        recipe.pop('energy')
    elif change == 'infinite_duration':
        recipe['energy'] = float('inf')
    elif change == 'missing_electricity':
        catalog.machines['stone-furnace'] = {'electric': True, 'burner': False}
        machine.pop('energy')
    before = deepcopy(state)
    assert planner._batch_collection(plan, 20) is plan
    assert state == before


def test_multi_input_wait_uses_scarcest_and_one_current_batch():
    catalog, state, planner, plan = setup_forecast()
    catalog.recipes[ITEM]['ingredients'].append({'name': 'stone', 'amount': 2, 'type': 'item'})
    state.factory['entities'][ROLE]['input']['stone'] = 4
    before = deepcopy(state)
    result = planner._batch_collection(plan, 20)
    assert result.steps[0].action == 'factory_wait'
    assert result.steps[0].threshold == 4  # one ready + two buffered + one current
    assert state == before


def test_planner_path_preserves_pickup_for_duplicate_input():
    catalog, state, planner, _ = setup_forecast()
    catalog.recipes[ITEM]['ingredients'].append(dict(catalog.recipes[ITEM]['ingredients'][0]))
    before = deepcopy(state)
    step = planner._need(ITEM, 20).steps[0]
    assert step.action == 'factory_extract'
    assert step.parameters['quantity'] == 1
    assert state == before


@pytest.mark.parametrize('prototype', [
    ['stone-furnace'],
    {'burner': 'false', 'electric': False},
    {'burner': False, 'electric': 'false'},
    {'burner': True, 'electric': 0},
    {'burner': 1, 'electric': True},
    {'burner': True},
    {'electric': True},
    {'burner': False, 'electric': False},
])
def test_invalid_power_evidence_preserves_extraction(prototype):
    catalog, state, planner, plan = setup_forecast()
    catalog.machines['stone-furnace'] = prototype
    state.factory['entities'][ROLE]['energy'] = 100
    assert planner._batch_collection(plan, 20) is plan


def test_fluid_input_with_malformed_prototype_preserves_extraction():
    catalog, _, planner, plan = setup_forecast()
    catalog.recipes[ITEM]['ingredients'][0]['type'] = 'fluid'
    catalog.machines['stone-furnace'] = ['stone-furnace']
    assert planner._batch_collection(plan, 20) is plan


@pytest.mark.parametrize('name', [[], {}, '', None, 42])
@pytest.mark.parametrize('fluid', [False, True])
def test_invalid_machine_name_preserves_extraction(name, fluid):
    catalog, state, planner, plan = setup_forecast()
    state.factory['entities'][ROLE]['name'] = name
    if fluid:
        catalog.recipes[ITEM]['ingredients'][0]['type'] = 'fluid'
    before = deepcopy(state)
    assert planner._batch_collection(plan, 20) is plan
    assert state == before


@pytest.mark.parametrize('section', ['products', 'ingredients'])
@pytest.mark.parametrize('field, value', [
    ('probability', 0.5),
    ('probability', True),
    ('probability', None),
    ('independent_probability', 0.5),
    ('independent_probability', True),
    ('independent_probability', None),
    ('shared_probability', 1),
    ('shared_probability', None),
    ('extra_count_fraction', 0.25),
    ('extra_count_fraction', False),
    ('extra_count_fraction', None),
])
def test_uncertain_recipe_count_preserves_pickup(section, field, value):
    catalog, state = production_state(output=1, buffered=8)
    catalog.recipes[ITEM][section][0][field] = value
    planner = ReadyWorkPlanner(catalog, state, 'rocket_launch')
    step = planner._need(ITEM, 20).steps[0]
    assert step.action == 'factory_extract'
    assert step.parameters['quantity'] == 1


@pytest.mark.parametrize('one, zero', [(1, 0), (1.0, 0.0)])
def test_deterministic_count_fields_allow_batch_wait(one, zero):
    catalog, state = production_state(output=1, buffered=8)
    for section in ('products', 'ingredients'):
        catalog.recipes[ITEM][section][0].update(
            probability=one, independent_probability=one, extra_count_fraction=zero)
    planner = ReadyWorkPlanner(catalog, state, 'rocket_launch')
    step = planner._need(ITEM, 20).steps[0]
    assert step.action == 'factory_wait'
    assert step.threshold == 10
