"""Recipe yield evidence must be unambiguous and arithmetically safe."""
from copy import deepcopy

import pytest

from jev_factorio.planning.decision_support import candidate_evidence
from jev_factorio.planning.mining_outposts import MiningOutpostPlanner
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
    {'type': 'fluid', 'amount': 2},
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


@pytest.mark.parametrize('output, ingredient, stack, batches, units', [
    (1.4, 1, 50, 10, 10),   # 14 / 1.4 rounds to exactly ten batches.
    (0.5, 0.5, 50, 20, 10),   # One planner step is capped at twenty batches.
    (1.5, 1.1, 50, 10, 11),  # 1.1 * 10 rounds to eleven inputs.
    (1.5, 1.1, 11, 10, 11),  # 11 / 1.1 fits ten batches in a stack.
])
def test_fractional_recipe_gather_matches_trigger_evidence(
        setup, output, ingredient, stack, batches, units):
    state, data, _ = setup
    recipe = data.recipes['iron-plate']
    recipe['products'][0]['amount'] = output
    recipe['ingredients'][0]['amount'] = ingredient
    data.stack_sizes['iron-ore'] = stack
    planner = MiningOutpostPlanner(data, state, 'rocket_launch')
    _, plan = planner._recipe('offshore-pump', ())
    assert plan.steps[0].action == 'factory_gather'
    quantity = plan.steps[0].parameters['quantity']
    assert quantity == units - state.inventory['iron-ore']
    direct, machine = requirements(state, data, plan.materials['native_research_trigger'])
    assert direct['planned_recipe_input_units'] == units
    assert machine['planned_recipe_batches'] == batches
    assert machine['planned_recipe_input_units'] == units
    evidence = candidate_evidence(state, data, [plan])[plan.id][
        'native_research_trigger_start_evidence']
    assert evidence['action_start_facts']['quantity'] == quantity


def test_fractional_input_is_subtracted_before_rounding_machine_shortfall(setup):
    state, data, trigger = setup
    data.recipes['iron-plate']['ingredients'][0]['amount'] = 0.5
    furnace = state.factory['entities']['recipe:iron-plate']
    furnace.update(recipe='iron-plate', crafting=True, input={'iron-ore': 1})
    _, machine = requirements(state, data, trigger)
    assert machine['machine_input_units_required_now'] == 6


@pytest.mark.parametrize('output', [5e-324, 1e-310, 1e-10])
def test_trigger_planner_rejects_unsupported_batch_count(setup, output):
    state, data, _ = setup
    data.recipes['iron-plate']['products'][0]['amount'] = output
    planner = MiningOutpostPlanner(data, state, 'rocket_launch')
    with pytest.raises(ValueError, match='batch count'):
        planner._recipe('offshore-pump', ())


@pytest.mark.parametrize('amount, stack', [
    (5e-324, 50), (1e-10, 50), (1, 10**400), (1, 2**31), (1, True),
    (10**400, 50),
])
def test_trigger_planner_rejects_unsupported_stack_calculation(setup, amount, stack):
    state, data, trigger = setup
    data.recipes['iron-plate']['ingredients'][0]['amount'] = amount
    data.stack_sizes['iron-ore'] = stack
    assert requirements(state, data, trigger)[1] is None
    planner = MiningOutpostPlanner(data, state, 'rocket_launch')
    with pytest.raises(ValueError):
        planner._recipe('offshore-pump', ())


def test_trigger_planner_rejects_oversized_buffer_during_ledger_capture(setup):
    state, data, _ = setup
    data.recipes['iron-plate']['ingredients'][0]['amount'] = 0.5
    state.factory['entities']['recipe:iron-plate']['input']['iron-ore'] = 10**400
    with pytest.raises(ValueError, match='Invalid quantity for iron-ore'):
        MiningOutpostPlanner(data, state, 'rocket_launch')


@pytest.mark.parametrize('output, ingredient', [(1e-307, 2.0), (1e-10, 10**300)])
def test_trigger_planner_rejects_unrepresentable_scaled_ingredients(setup, output, ingredient):
    state, data, _ = setup
    recipe = data.recipes['iron-plate']
    recipe['products'][0]['amount'] = output
    recipe['ingredients'][0]['amount'] = ingredient
    planner = MiningOutpostPlanner(data, state, 'rocket_launch')
    with pytest.raises(ValueError, match='quantity'):
        planner._recipe('offshore-pump', ())
