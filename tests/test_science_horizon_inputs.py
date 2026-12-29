"""Malformed optional research lookahead never interrupts immediate ready work."""
import pytest

from jev_factorio.planning.demand import horizon_demands
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_demand_service import science_state
from test_factory import machine


@pytest.mark.parametrize('field,value', [
    ('research_progress', 10**1000), ('research_progress', float('inf')),
    ('research_progress', True),
])
def test_bad_progress_keeps_only_immediate_demand(field, value):
    state, data = science_state()
    state.factory[field] = value
    assert horizon_demands(state, data, 'rocket_launch', 'green', 2) == {'green': 2}
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    planner._set_focus('green', 2)
    assert planner.focus == ('green', 2)


def test_missing_progress_skips_science_but_explicit_zero_works():
    state, data = science_state()
    del state.factory['research_progress']
    assert horizon_demands(state, data, 'rocket_launch', 'green', 2) == {'green': 2}
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    planner._set_focus('green', 2)
    assert planner.demands == {'green': 2}
    state.factory['research_progress'] = 0
    assert horizon_demands(state, data, 'rocket_launch', 'green', 2) == {
        'green': 40, 'red': 40,
    }


def test_ordinary_progress_does_not_request_a_fully_stocked_pack():
    state, data = science_state()
    data.technologies['study']['count'] = 50
    state.factory['research_progress'] = 0.6
    assert horizon_demands(state, data, 'rocket_launch', 'green', 2) == {'green': 20}


@pytest.mark.parametrize('count,amount,progress,stock', [
    (10**18, 1, 0.6, 400000000000000000),
    (2**52, 4, 0.5, 2**53),
])
def test_oversized_partial_progress_discards_slice_and_keeps_burner(count, amount, progress, stock):
    state, data = science_state()
    data.technologies['study']['count'] = count
    data.technologies['study']['ingredients'] = [
        {'name': 'other', 'amount': 1}, {'name': 'red', 'amount': amount},
    ]
    state.factory['research_progress'] = progress
    state.factory['entities']['utility:lab']['input'] = {'red': stock}
    state.factory['entities']['burner'] = machine('boiler', unit_number=99, fuel={})
    assert horizon_demands(state, data, 'rocket_launch', 'coal', 3) == {'coal': 50}


@pytest.mark.parametrize('count,stock,expected', [
    (2**54 + 3, 2**54 + 3, 0),
    (2**54 + 1, 2**54, 1),
])
def test_large_count_preserves_whole_packs_before_lab_deduction(count, stock, expected):
    state, data = science_state()
    state.factory['research_progress'] = 0.0
    data.technologies['study']['count'] = count
    data.technologies['study']['ingredients'] = [{'name': 'red', 'amount': 1}]
    state.factory['entities']['utility:lab']['input'] = {'red': stock}
    demands = horizon_demands(state, data, 'rocket_launch', 'green', 2)
    assert demands == ({'green': 2, 'red': expected} if expected else {'green': 2})


def test_bad_second_pack_discards_the_whole_speculative_bill_but_keeps_burner():
    state, data = science_state()
    data.technologies['study']['ingredients'][1]['amount'] = 10**1000
    state.factory['entities']['burner'] = machine('boiler', unit_number=99, fuel={})
    assert horizon_demands(state, data, 'rocket_launch', 'coal', 3) == {'coal': 50}
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    planner._set_focus('green', 3)
    assert planner.demands == {'green': 3}


def test_nonfinite_research_count_is_ignored_atomically():
    state, data = science_state()
    data.technologies['study']['count'] = float('inf')
    assert horizon_demands(state, data, 'rocket_launch', 'green', 4) == {'green': 4}


@pytest.mark.parametrize('ingredients', [
    None,
    {},
    [{'name': 'red', 'amount': 2}, {}],
    [{'name': 'red', 'amount': 0}],
])
def test_malformed_pack_rows_are_ignored_atomically(ingredients):
    state, data = science_state()
    data.technologies['study']['ingredients'] = ingredients
    assert horizon_demands(state, data, 'rocket_launch', 'green', 4) == {'green': 4}


def test_valid_progress_lab_deduction_shared_max_and_bounds():
    state, data = science_state()
    data.technologies['study']['ingredients'] = [{'name': 'green', 'amount': 2},
        {'name': 'red', 'amount': 1}]
    state.factory['research_progress'] = .5
    state.factory['entities']['utility:lab']['input'] = {'green': 15, 'red': 20}
    assert horizon_demands(state, data, 'rocket_launch', 'green', 30) == {'green': 40, 'red': 30}
    data.technologies['study']['count'] = 1000
    assert horizon_demands(state, data, 'rocket_launch', 'green', 1)['green'] == 40
    data.technologies['study']['trigger'] = True
    assert horizon_demands(state, data, 'rocket_launch', 'green', 1) == {'green': 1}


def test_science_slice_stops_after_eight_packs():
    state, data = science_state()
    names = [f'pack-{index}' for index in range(9)]
    data.technologies['study']['ingredients'] = [
        {'name': name, 'amount': 1} for name in names
    ]
    demands = horizon_demands(state, data, 'rocket_launch', 'green', 1)
    assert all(name in demands for name in names[:8])
    assert names[8] not in demands


def test_invalid_lab_quantity_discards_science_slice_and_keeps_burner():
    state, data = science_state()
    state.factory['entities']['utility:lab']['input']['green'] = float('nan')
    state.factory['entities']['burner'] = machine('boiler', unit_number=99, fuel={})
    assert horizon_demands(state, data, 'rocket_launch', 'coal', 3) == {'coal': 50}


@pytest.mark.parametrize('field', ['lab', 'input'])
def test_missing_lab_or_input_preserves_burner_demand(field):
    state, data = science_state()
    if field == 'lab':
        state.factory['entities']['utility:lab'] = None
    else:
        state.factory['entities']['utility:lab']['input'] = None
    state.factory['entities']['burner'] = machine('boiler', unit_number=99, fuel={})
    assert horizon_demands(state, data, 'rocket_launch', 'coal', 3) == {'coal': 50}


@pytest.mark.parametrize('count,second_amount', [(10**1000, 1), (10**200, 10**200)])
def test_unrepresentable_count_or_product_discards_entire_slice(count, second_amount):
    state, data = science_state()
    data.technologies['study']['count'] = count
    data.technologies['study']['ingredients'][1]['amount'] = second_amount
    assert horizon_demands(state, data, 'rocket_launch', 'green', 2) == {'green': 2}


def test_fractional_second_pack_stock_discards_entire_slice():
    state, data = science_state()
    state.factory['entities']['utility:lab']['input']['green'] = 99.5
    assert horizon_demands(state, data, 'rocket_launch', 'green', 2) == {'green': 2}
    state.factory['entities']['utility:lab']['input']['green'] = 99.0
    demands = horizon_demands(state, data, 'rocket_launch', 'green', 2)
    assert demands == {'green': 2, 'red': 40}
    assert all(type(value) is int for value in demands.values())


@pytest.mark.parametrize('row', [
    {'name': 'green', 'amount': 1, 'type': 'fluid'},
    {'name': 'green', 'amount': 1.5},
    {'name': 'green', 'amount': 1, 'probability': .5},
    {'name': 'green', 'amount': 1, 'amount_min': 1},
    {'name': 'red', 'amount': 1},
    {'name': 'red', 'amount': 3},
])
def test_invalid_second_pack_discards_entire_slice(row):
    state, data = science_state()
    data.technologies['study']['ingredients'][1] = row
    assert horizon_demands(state, data, 'rocket_launch', 'green', 2) == {'green': 2}
