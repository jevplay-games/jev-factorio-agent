"""Uninspectable unrelated entities cannot suppress the selected transfer."""
from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.service_policy import ServiceBudget
from jev_factorio.planning.service_visits import service_visit
from test_demand_service import visit_fixture
from test_factory import machine
from test_phase2_automation import lab_fixture


def fixture(kind):
    if kind == 'lab':
        state, data, planner, first = lab_fixture()
        reserved = {'green': 7}
        optional = planner._transfer('utility:lab', 'green', 1).steps[0]
        cell = {'utility:lab'}
    else:
        state, data, row, planner, first = visit_fixture()
        reserved = {'coal': 7, 'iron-ore': 3}
        optional = planner._transfer(row['source'], 'coal', 1).steps[0]
        cell = {row['source'], row['chest_role']} | {part['role'] for part in row['parts'].values()}
    planner.ledger = SupplyLedger.capture(state, data, reserved=reserved)
    return state, planner, first, optional, cell


@pytest.mark.parametrize('kind', ['lab', 'output'])
@pytest.mark.parametrize('role,row', [
    ('other:missing', None),
    ('other:list', []),
    ('other:missing-name', {}),
    ('other:unhashable-name', {'name': []}),
    ('other:unknown-name', {'name': 'unlisted-machine'}),
    (123, {'name': 'stone-furnace', 'crafting': False}),
])
def test_uninspectable_other_entity_preserves_original_and_reservations(kind, role, row):
    state, planner, first, optional, cell = fixture(kind)
    state.factory['entities'][role] = row
    original = deepcopy(first)
    inventory = deepcopy(state.inventory)
    factory = deepcopy(state.factory)
    ledger = deepcopy(planner.ledger)
    budget = ServiceBudget(planner, first.steps[0], cell)
    assert not budget.admit(optional)
    assert budget.summary()['rejections'] == {'other_cell_emergency': 1}
    assert budget.extra_ticks == 0
    visit = service_visit(planner, first)
    assert visit == original
    assert visit.steps[0].parameters['quantity'] == original.steps[0].parameters['quantity']
    assert visit.steps[0].parameters['receipt'] == original.steps[0].parameters['receipt']
    assert state.inventory == inventory and state.factory == factory
    assert planner.ledger == ledger


@pytest.mark.parametrize('kind', ['lab', 'output'])
@pytest.mark.parametrize('other,allowed', [
    (machine('stone-furnace', crafting=False, fuel=None), True),
    (machine('boiler', fuel={'coal': 2}), True),
    (machine('boiler', fuel={'coal': 1}), False),
])
def test_idle_burner_and_boiler_controls(kind, other, allowed):
    state, planner, first, optional, cell = fixture(kind)
    role = 'utility:boiler' if other['name'] == 'boiler' else 'other:idle'
    state.factory['entities'][role] = other
    budget = ServiceBudget(planner, first.steps[0], cell)
    assert budget.admit(optional) is allowed
    visit = service_visit(planner, first)
    assert visit.steps[0] == first.steps[0]
    assert (len(visit.steps) > 1) is allowed
    if allowed and kind == 'lab':
        assert visit.steps[1].parameters['quantity'] == 13
    if allowed and kind == 'output':
        assert next(step for step in visit.steps if step.parameters['item'] == 'coal').costs == {'coal': 43}
