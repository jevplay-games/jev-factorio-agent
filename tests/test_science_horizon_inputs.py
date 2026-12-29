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
