from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.service_visits import service_visit
from test_factory import machine
from test_phase2_automation import lab_fixture
from test_demand_service import visit_fixture


@pytest.mark.parametrize('role,name', [('utility:boiler', 'boiler'), ('other:burner', 'stone-furnace')])
@pytest.mark.parametrize('fuel', [None, [], 'coal', 3, {'coal': None}, {'coal': True},
                                  {'coal': -1}, {'coal': float('nan')}, {'coal': float('inf')}, {}])
def test_bad_or_empty_emergency_fuel_retains_first_transfer(role, name, fuel):
    state, _, planner, first = lab_fixture()
    state.factory['entities'][role] = machine(name, unit_number=123, fuel=fuel, crafting=True)
    before = deepcopy(first)
    assert service_visit(planner, first) == before
    assert first.steps[0].parameters['receipt'] == before.steps[0].parameters['receipt']


@pytest.mark.parametrize('role,name', [('utility:boiler', 'boiler'), ('other:burner', 'stone-furnace')])
@pytest.mark.parametrize('fuel', [{'coal': 2}, {'coal': 10**1000}])
def test_valid_emergency_fuel_allows_science_grouping(role, name, fuel):
    state, _, planner, first = lab_fixture()
    state.factory['entities'][role] = machine(name, unit_number=123, fuel=fuel, crafting=True)
    visit = service_visit(planner, first)
    assert visit.steps[0] == first.steps[0]
    assert visit.steps[1].parameters['item'] == 'green'
    assert visit.steps[1].parameters['quantity'] == 20


def test_science_grouping_respects_reserved_stock():
    state, data, planner, first = lab_fixture()
    planner.ledger = SupplyLedger.capture(state, data, reserved={'green': 7})
    visit = service_visit(planner, first)
    assert visit.steps[0] == first.steps[0]
    assert visit.steps[1].parameters['quantity'] == 13


@pytest.mark.parametrize('coordinate', [10**1000, 1e308])
def test_unrepresentable_first_travel_preserves_plan(coordinate):
    state, _, planner, first = lab_fixture()
    state.player_position = [-coordinate, 0]
    state.factory['entities']['utility:lab']['position'] = {'x': coordinate, 'y': 0}
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('coordinate', [10**1000, 1e308])
def test_unrepresentable_extra_leg_preserves_plan(coordinate):
    state, _, row, planner, first = visit_fixture()
    state.player_position = [coordinate, 0]
    state.factory['entities'][row['chest_role']]['position'] = {'x': coordinate, 'y': 0}
    state.factory['entities'][row['source']]['position'] = {'x': -coordinate, 'y': 0}
    assert service_visit(planner, first) == first


def test_malformed_fuel_on_inactive_unrelated_machine_does_not_block_grouping():
    state, _, planner, first = lab_fixture()
    state.factory['entities']['other:idle'] = machine('stone-furnace', unit_number=123,
                                                    fuel=None, crafting=False)
    assert len(service_visit(planner, first).steps) == 2


def test_large_integer_carried_stock_does_not_overflow_validation():
    from jev_factorio.planning.service_policy import carried_stock

    state, _, planner, _ = lab_fixture()
    state.inventory['green'] = 10**1000
    assert carried_stock(planner)['green'] == 20
    planner.ledger.carried['green'] = 10**1000
    assert carried_stock(planner)['green'] == 10**1000
