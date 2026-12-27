"""Recipe yield evidence must be unambiguous and arithmetically safe."""
from copy import deepcopy

import pytest

from jev_factorio.planning.research_trigger import (
    current_machine_input_requirement, current_trigger, trigger_input_requirement,
)
from test_mining_outposts import native_steam_trigger_plan

PATH = ['offshore-pump', 'iron-plate', 'iron-ore']


@pytest.fixture
def setup():
    state, data, _ = native_steam_trigger_plan({'iron-ore': 3, 'coal': 5})
    trigger = current_trigger(state, data, 'steam-power', 'offshore-pump')
    return state, data, trigger


def requirements(state, data, trigger):
    return (trigger_input_requirement(state, data, trigger, 'iron-ore', PATH),
            current_machine_input_requirement(state, data, trigger, 'iron-ore', PATH))


@pytest.mark.parametrize('bad', [
    {'amount': 0}, {'amount': -1}, {'amount': True}, {'amount': float('nan')},
    {'amount': float('inf')}, {'amount': 2}, {'probability': True}, {'probability': False},
    {'probability': 0.5}, {'probability': float('nan')},
])
@pytest.mark.parametrize('order', [0, 1])
def test_duplicate_target_rows_are_rejected_in_both_orders(setup, bad, order):
    state, data, trigger = setup
    products = data.recipes['iron-plate']['products']
    extra = {**deepcopy(products[0]), **bad}
    products.insert(order, extra)
    assert current_trigger(state, data, 'steam-power', 'offshore-pump') is None
    assert requirements(state, data, trigger) == (None, None)


@pytest.mark.parametrize('bad', [
    {'amount': True}, {'amount': 0}, {'amount': float('nan')},
    {'amount': float('inf')}, {'probability': True}, {'probability': False},
    {'probability': 0.5}, {'probability': float('inf')},
])
def test_invalid_single_target_yield_is_rejected_everywhere(setup, bad):
    state, data, trigger = setup
    data.recipes['iron-plate']['products'][0].update(bad)
    assert current_trigger(state, data, 'steam-power', 'offshore-pump') is None
    assert requirements(state, data, trigger) == (None, None)


@pytest.mark.parametrize('modifier', [
    {'extra_count_fraction': 0.5}, {'extra_count_fraction': True},
    {'independent_probability': 0.5}, {'independent_probability': True},
    {'shared_probability': 1}, {'amount_min': 1}, {'amount_max': 1},
    {'percent_spoiled': 0}, {'quality_min': 'normal'},
    {'quality_max': 'normal'}, {'quality_change': 0},
])
def test_variable_or_unsupported_target_modifiers_are_rejected_everywhere(setup, modifier):
    state, data, trigger = setup
    data.recipes['iron-plate']['products'][0].update(modifier)
    assert current_trigger(state, data, 'steam-power', 'offshore-pump') is None
    assert requirements(state, data, trigger) == (None, None)


def test_neutral_target_modifiers_are_accepted(setup):
    state, data, trigger = setup
    data.recipes['iron-plate']['products'][0].update(
        probability=1, independent_probability=1, extra_count_fraction=0)
    assert current_trigger(state, data, 'steam-power', 'offshore-pump') is not None
    assert all(requirements(state, data, trigger))


@pytest.mark.parametrize('yield_amount', [5e-324, 1e-310])
def test_tiny_output_does_not_overflow_or_create_false_requirement(setup, yield_amount):
    state, data, trigger = setup
    data.recipes['iron-plate']['products'][0]['amount'] = yield_amount
    assert requirements(state, data, trigger) == (None, None)


def test_multi_unit_yield_accounts_for_buffered_and_inflight_inputs(setup):
    state, data, trigger = setup
    data.recipes['iron-plate']['products'][0]['amount'] = 2
    furnace = state.factory['entities']['recipe:iron-plate']
    furnace.update(recipe='iron-plate', crafting=True, input={'iron-ore': 2})
    direct, machine = requirements(state, data, trigger)
    assert direct['planned_recipe_input_units'] == 7
    assert machine['planned_recipe_batches'] == 7
    assert machine['machine_input_in_flight'] == 1
    assert machine['machine_input_units_required_now'] == 4


def test_extreme_ingredient_and_stack_quantities_fail_closed(setup):
    state, data, trigger = setup
    data.recipes['iron-plate']['ingredients'][0]['amount'] = 10**400
    assert requirements(state, data, trigger) == (None, None)
    data.recipes['iron-plate']['ingredients'][0]['amount'] = 5e-324
    data.stack_sizes['iron-ore'] = 10**400
    direct, machine = requirements(state, data, trigger)
    assert direct['planned_recipe_input_units'] == 1
    assert machine is None


def test_extreme_buffered_quantity_is_declined(setup):
    state, data, trigger = setup
    data.recipes['iron-plate']['ingredients'][0]['amount'] = 0.5
    state.factory['entities']['recipe:iron-plate']['input']['iron-ore'] = 10**400
    assert current_machine_input_requirement(state, data, trigger, 'iron-ore', PATH) is None


def test_other_products_do_not_make_target_ambiguous(setup):
    state, data, trigger = setup
    data.recipes['iron-plate']['products'].append(
        {'type': 'item', 'name': 'copper-plate', 'amount': 1})
    assert current_trigger(state, data, 'steam-power', 'offshore-pump') is not None
    assert all(requirements(state, data, trigger))


def test_stack_ratio_and_input_product_overflow_are_declined(setup):
    state, data, trigger = setup
    ingredient = data.recipes['iron-plate']['ingredients'][0]
    ingredient['amount'] = 5e-324
    assert requirements(state, data, trigger)[1] is None
    ingredient['amount'] = 2**31 - 1
    assert requirements(state, data, trigger) == (None, None)


def test_refused_evidence_does_not_change_observation_or_recipe(setup):
    state, data, trigger = setup
    products = data.recipes['iron-plate']['products']
    products.append(deepcopy(products[0]))
    before_state = deepcopy(state)
    before_recipe = deepcopy(data.recipes['iron-plate'])
    assert current_trigger(state, data, 'steam-power', 'offshore-pump') is None
    assert requirements(state, data, trigger) == (None, None)
    assert state == before_state
    assert data.recipes['iron-plate'] == before_recipe
