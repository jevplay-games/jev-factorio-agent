"""Synthetic research forecasts and the capacity placement preflight."""
from copy import deepcopy

import pytest

from jev_factorio.planning.background_work import independent_candidates
from jev_factorio.planning.capacity_evidence import capacity_evidence, expansion_ready
from jev_factorio.planning.economics import remaining_products
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from jev_factorio.planning.scheduling import ready_research_work
from test_capacity_evidence import ROLE, fixture, warm
from test_economic_production import economic_catalog, economic_state
from test_factory import machine, recipe


def invalid_case(data, state, case):
    tech = data.technologies['study']
    if case == 'missing_progress': state.factory.pop('research_progress')
    elif case == 'non_science': tech['ingredients'] = [{'name': 'iron-plate', 'amount': 1}]
    elif case == 'mixed_non_science': tech['ingredients'].append({'name': 'iron-plate', 'amount': 1})
    elif case == 'unresolved_pack':
        tech['ingredients'].append({'name': 'unknown-science-pack', 'amount': 1})
    elif case == 'disabled': tech['enabled'] = False
    elif case == 'overflowing_shortage':
        data.recipes['automation-science-pack']['ingredients'].append(
            {'name': 'wood', 'type': 'item', 'amount': 1e307})
    elif case == 'completed': state.factory['research_progress'] = 1
    elif case == 'researched': state.researched.append('study')
    elif case == 'catalog_researched': tech['researched'] = True
    elif case == 'ninth': tech['ingredients'].extend([{'name': f'pack-{i}', 'amount': 1} for i in range(7)] + [{'name': '', 'amount': 1}])
    elif case == 'too_many': tech['ingredients'].extend([{'name': f'pack-{i}', 'amount': 1} for i in range(8)])
    elif case == 'duplicate': tech['ingredients'].append(dict(tech['ingredients'][0]))
    elif case == 'empty': tech['ingredients'] = []
    elif case == 'fluid': tech['ingredients'][0]['type'] = 'fluid'
    elif case == 'bad_row': tech['ingredients'].append(None)
    elif case == 'count_zero': tech['count'] = 0
    elif case == 'count_fraction': tech['count'] = 1.5
    elif case == 'count_bool': tech['count'] = True
    elif case == 'count_huge': tech['count'] = 10 ** 400
    elif case == 'amount_zero': tech['ingredients'][0]['amount'] = 0
    elif case == 'amount_fraction': tech['ingredients'][0]['amount'] = 0.5
    elif case == 'amount_bool': tech['ingredients'][0]['amount'] = True
    elif case == 'amount_huge': tech['ingredients'][0]['amount'] = 10 ** 400
    elif case == 'range': tech['ingredients'][0].update(amount_min=1, amount_max=3)
    elif case in ('probability', 'independent_probability', 'shared_probability',
                  'extra_count_fraction', 'percent_spoiled', 'quality_min',
                  'quality_max', 'quality_change'):
        tech['ingredients'][0][case] = 0.5
    elif case == 'progress_bool': state.factory['research_progress'] = True
    elif case == 'progress_nan': state.factory['research_progress'] = float('nan')
    elif case == 'progress_negative': state.factory['research_progress'] = -0.1
    elif case == 'lab_negative': state.factory['entities']['utility:lab']['input'] = {'automation-science-pack': -1}
    elif case == 'lab_nan': state.factory['entities']['utility:lab']['input'] = {'automation-science-pack': float('nan')}
    elif case == 'lab_bool': state.factory['entities']['utility:lab']['input'] = {'automation-science-pack': True}
    elif case == 'lab_fraction': state.factory['entities']['utility:lab']['input'] = {'automation-science-pack': 0.5}
    elif case == 'other_lab_fraction': state.factory['entities']['utility:lab']['input'] = {'other-pack': 0.5}
    elif case == 'lab_bad_mapping': state.factory['entities']['utility:lab']['input'] = None


INVALID = ['disabled', 'overflowing_shortage', 'missing_progress', 'non_science', 'mixed_non_science',
           'unresolved_pack', 'completed', 'researched', 'catalog_researched', 'ninth', 'too_many',
           'duplicate', 'empty', 'fluid', 'bad_row', 'count_zero', 'count_fraction',
           'count_bool', 'count_huge', 'amount_zero', 'amount_fraction', 'amount_bool',
           'amount_huge', 'range', 'probability', 'independent_probability', 'shared_probability',
           'extra_count_fraction', 'percent_spoiled', 'quality_min', 'quality_max', 'quality_change',
           'progress_bool', 'progress_nan', 'progress_negative',
           'lab_negative', 'lab_nan', 'lab_bool', 'lab_fraction', 'other_lab_fraction', 'lab_bad_mapping']


@pytest.mark.parametrize('case', INVALID)
def test_invalid_research_cannot_support_forecast_or_capacity(case):
    data, state = fixture()
    warm(data, state)
    assert capacity_evidence(state, data, ROLE) is not None
    assert expansion_ready(state, data, ROLE)
    invalid_case(data, state, case)
    before = deepcopy(state.factory)
    assert remaining_products(state, data) == {}
    assert not expansion_ready(state, data, ROLE)
    # No authoritative state is changed by a refused optional forecast.
    assert repr(state.factory) == repr(before)


def test_fractional_progress_multi_pack_and_shared_stock():
    data, state = economic_catalog(), economic_state()
    data.recipes['logistic-science-pack'] = recipe('logistic-science-pack', {'iron-plate': 2})
    data.technologies['study']['ingredients'].append({'name': 'logistic-science-pack', 'amount': 2})
    state.factory['research_progress'] = 0.95
    state.factory['entities']['utility:lab']['input'] = {'automation-science-pack': 3, 'logistic-science-pack': 4}
    state.inventory['iron-plate'] = 5
    result = remaining_products(state, data)
    assert result['automation-science-pack'] == 8
    assert result['logistic-science-pack'] == 17
    assert result['iron-plate'] == 37


@pytest.mark.parametrize('progress, stock, amount, needed', [
    (0, 2**60, 2**60 + 129, 129),
    (0.0, float(2**60), 2**60 + 129, 129),
    (0.5, 2**60, 2 * (2**60 + 129), 129),
    (0, 2**60, 2**60 + 131, 131),
])
def test_large_lab_stock_preserves_capacity_threshold(progress, stock, amount, needed):
    data, state = fixture()
    warm(data, state)
    pack = 'automation-science-pack'
    tech = data.technologies['study']
    tech['count'] = 1
    tech['ingredients'][0]['amount'] = amount
    state.factory['research_progress'] = progress
    state.factory['entities']['utility:lab']['input'] = {pack: stock}

    products = remaining_products(state, data)
    assert products[pack] == needed
    # Carried stock, queued batches and the in-flight plate all count once.
    assert products['iron-plate'] == needed - 20 - 30 - 1
    assert expansion_ready(state, data, ROLE) == (products['iron-plate'] >= 80)


@pytest.mark.parametrize('collectible', [0, 127])
def test_inexact_pack_demand_cannot_inflate_work_after_shared_stock(collectible):
    data, state = fixture()
    warm(data, state)
    pack = 'automation-science-pack'
    tech = data.technologies['study']
    tech['count'] = 1
    # Either the demand rounds up or adding collectible packs loses their credit.
    tech['ingredients'][0]['amount'] = 2**60 + collectible + 129
    state.inventory[pack] = 2**60
    state.factory['entities']['recipe:' + pack] = machine(
        'assembling-machine-1', unit_number=25, recipe=pack, output={pack: collectible})
    assert remaining_products(state, data) == {}
    assert not expansion_ready(state, data, ROLE)


def test_fully_supplied_lab_needs_no_products_or_extra_placement():
    data, state = fixture()
    warm(data, state)
    state.factory['entities']['utility:lab']['input'] = {'automation-science-pack': 200}
    assert remaining_products(state, data) == {}
    assert not expansion_ready(state, data, ROLE)


def test_neutral_modifiers_and_integral_float_lab_count_are_supported():
    data, state = fixture()
    warm(data, state)
    data.technologies['study']['ingredients'][0].update(
        probability=1, independent_probability=1, extra_count_fraction=0)
    state.factory['entities']['utility:lab']['input'] = {'automation-science-pack': 1.0}
    assert remaining_products(state, data)
    assert expansion_ready(state, data, ROLE)


def test_unsupported_arithmetic_in_expansion_is_optional(monkeypatch):
    data, state = fixture()
    warm(data, state)
    def fail(*args, **kwargs):
        raise OverflowError('unsupported arithmetic')
    monkeypatch.setattr(type(data), 'material_demands', fail)
    assert remaining_products(state, data) == {}
    assert not expansion_ready(state, data, ROLE)


@pytest.mark.parametrize('case', ['missing_progress', 'unresolved_pack'])
def test_invalid_lookahead_cannot_turn_handcraft_into_placement(case):
    data, state = economic_catalog(), economic_state()
    invalid_case(data, state, case)
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    plan = planner._need('automation-science-pack', 20)
    assert plan.steps[0].action == 'factory_craft'
    assert plan.steps[0].parameters['recipe'] == 'automation-science-pack'


def test_immediate_work_still_justifies_placement_without_progress():
    data, state = economic_catalog(), economic_state()
    invalid_case(data, state, 'missing_progress')
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    plan = planner._need('automation-science-pack', 50)
    assert plan.steps[0].action == 'factory_place'
    assert plan.materials['economics']['workload'] == 50


def test_speculative_ingredient_target_cannot_authorize_investment():
    data, state = economic_catalog(), economic_state()
    invalid_case(data, state, 'missing_progress')
    data.recipes['automation-science-pack'] = recipe('automation-science-pack', {'iron-gear-wheel': 1})
    data.recipes['iron-gear-wheel']['energy'] = 5
    state.inventory['iron-plate'] = 80
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    planner._set_focus('automation-science-pack', 20)
    worker = planner._candidate_worker()
    plan = worker._need('iron-gear-wheel', planner.targets['iron-gear-wheel'])
    assert plan.steps[0].action == 'factory_craft'


def test_mixed_science_accepts_raw_fluids_but_requires_refining():
    data, state = fixture()
    warm(data, state)
    plates = remaining_products(state, data)['iron-plate']
    pack = 'chemical-science-pack'
    data.technologies['study']['ingredients'].append({'name': pack, 'amount': 1})
    data.recipes[pack] = recipe(pack, {'sulfur': 1})
    sulfur = recipe('sulfur', {'water': 30, 'petroleum-gas': 30}, category='chemistry')
    for ingredient in sulfur['ingredients']:
        ingredient['type'] = 'fluid'
    data.recipes['sulfur'] = sulfur
    refining = recipe('basic-oil-processing', {'crude-oil': 100}, category='oil-processing',
                      product='petroleum-gas')
    refining['ingredients'][0]['type'] = 'fluid'
    refining['products'][0].update(type='fluid', amount=45)
    data.recipes[refining['name']] = refining

    products = remaining_products(state, data)
    assert products['iron-plate'] == plates
    assert products[pack] == 200
    assert expansion_ready(state, data, ROLE)

    refining['enabled'] = False
    assert remaining_products(state, data) == {}
    assert not expansion_ready(state, data, ROLE)


def test_missing_manufactured_input_blocks_entire_capacity_forecast():
    data, state = fixture()
    warm(data, state)
    assert expansion_ready(state, data, ROLE)
    pack = 'logistic-science-pack'
    data.recipes[pack] = recipe(pack, {'electronic-circuit': 1})
    data.technologies['study']['ingredients'].append({'name': pack, 'amount': 1})
    assert remaining_products(state, data) == {}
    assert not expansion_ready(state, data, ROLE)
    state.inventory['electronic-circuit'] = 200
    assert expansion_ready(state, data, ROLE)


@pytest.mark.parametrize('route', ['plan', 'wait', 'background'])
@pytest.mark.parametrize('case', ['missing_progress', 'disabled'])
def test_lead_time_reserve_requires_valid_forecast(route, case):
    data, state = economic_catalog(), economic_state()
    state._lead_time_supply = True
    valid = ReadyWorkPlanner(data, state, 'rocket_launch').plan()
    assert valid.steps[0].action == 'factory_place'
    invalid_case(data, state, case)
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    if route == 'background':
        plans = independent_candidates('rocket_launch', state, data)
        assert all(plan.steps[0].action != 'factory_place' for plan in plans)
        plan = plans[0]
    elif route == 'wait':
        passive = planner._wait('research_progress', 'study', 0.01, identity='study:epoch')
        plan = ready_research_work(planner, passive)
    else:
        plan = planner.plan()
        assert plan.materials['scheduling']['amount'] == 115
        assert planner._workload('automation-science-pack') == 20
    assert plan.steps[0].action == 'factory_craft'
    assert plan.steps[0].parameters['recipe'] == 'automation-science-pack'


def test_reserve_does_not_inflate_immediate_ingredient_work():
    data, state = economic_catalog(), economic_state()
    state._lead_time_supply = True
    invalid_case(data, state, 'missing_progress')
    pack = 'automation-science-pack'
    data.recipes[pack] = recipe(pack, {'iron-gear-wheel': 2})
    data.recipes['iron-gear-wheel']['energy'] = 5
    state.inventory['iron-plate'] = 80
    state.factory['entities']['utility:lab']['input'] = {pack: 15}
    plan = ReadyWorkPlanner(data, state, 'rocket_launch').plan()
    assert plan.steps[0].action == 'factory_craft'
    assert plan.steps[0].parameters['recipe'] == 'iron-gear-wheel'


@pytest.mark.parametrize('route', ['plan', 'background'])
def test_next_research_ingredients_are_not_immediate_work(route):
    data, state = economic_catalog(), economic_state()
    invalid_case(data, state, 'missing_progress')
    state.factory['entities']['utility:lab']['input'] = {'automation-science-pack': 200}
    state.inventory['iron-plate'] = 80
    pack = 'logistic-science-pack'
    data.technologies['rocket-silo']['ingredients'] = [{'name': pack, 'amount': 1}]
    data.recipes[pack] = recipe(pack, {'iron-gear-wheel': 2})
    data.recipes['iron-gear-wheel']['energy'] = 5

    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    plans = ([planner.plan()] if route == 'plan'
             else independent_candidates('rocket_launch', state, data))
    assert plans and all(plan.steps[0].action != 'factory_place' for plan in plans)
    assert plans[0].steps[0].action == 'factory_craft'
    assert plans[0].steps[0].parameters['recipe'] == 'iron-gear-wheel'
    assert planner._need('iron-gear-wheel', 40).steps[0].action == 'factory_place'


def test_combined_plate_stock_outside_safe_range_declines_forecast():
    data, state = fixture()
    # Both carried and queued plates fit separately, but their sum does not.
    state.inventory['iron-plate'] = 2**53 - 30
    assert remaining_products(state, data) == {}
