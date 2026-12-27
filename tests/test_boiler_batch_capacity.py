"""Native-shaped boiler batching uses free space for additional coal only."""
from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_factory import catalog, machine, snapshot


def boiler_fixture(carried=1, headroom=3, held=0, burner_room=None):
    state = snapshot(inventory={'coal': carried}, nearby_resources={'coal': 2})
    state.world_kind = 'fle'
    state.factory['entities']['utility:boiler'] = machine(
        'boiler', unit_number=901, fuel={'coal': 1},
        **({'fuel_insertable': {'coal': burner_room}} if burner_room is not None else {}))
    if headroom is not None:
        state.factory['inventory_insertable'] = {'coal': headroom}
    data = catalog()
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    if held:
        planner.ledger = SupplyLedger.capture(state, data, reserved={'coal': held})
    return state, data, planner


@pytest.mark.parametrize('headroom,quantity,target', [(3, 3, 4), (2, 2, 3), (None, 3, 4), (10, 3, 4)])
def test_pickup_bounds_additional_coal_and_reports_usable_target(headroom, quantity, target):
    state, data, planner = boiler_fixture(headroom=headroom)
    before = deepcopy(state.inventory)
    plan = planner._fuel('utility:boiler', ())
    assert state.inventory == before
    assert plan.steps[0].action == 'factory_gather'
    assert plan.steps[0].parameters['quantity'] == quantity
    assert plan.materials['fuel_service']['acquisition_target'] == target
    assert plan.materials['fuel_service']['reserve'] == 0
    state.inventory['coal'] += quantity
    if headroom is not None:
        state.factory['inventory_insertable']['coal'] -= quantity
    replanned = ReadyWorkPlanner(data, state, 'rocket_launch')._fuel('utility:boiler', ())
    assert replanned.steps[0].action == 'factory_insert'
    assert replanned.steps[0].parameters['quantity'] == target


def test_zero_room_transfers_spendable_stock():
    _, _, planner = boiler_fixture(headroom=0)
    plan = planner._fuel('utility:boiler', ())
    assert plan.steps[0].action == 'factory_insert'
    assert plan.steps[0].parameters['quantity'] == 1
    assert plan.materials['fuel_service']['acquisition_target'] == 1


def test_zero_room_and_no_spendable_stock_fails_without_mutation():
    state, _, planner = boiler_fixture(carried=1, headroom=0, held=1)
    before = deepcopy(state)
    with pytest.raises(ValueError, match='capacity'):
        planner._fuel('utility:boiler', ())
    assert state == before


def test_reserved_stock_is_not_spendable_after_pickup():
    state, data, planner = boiler_fixture(carried=3, headroom=3, held=2)
    plan = planner._fuel('utility:boiler', ())
    assert plan.steps[0].parameters['quantity'] == 3
    assert plan.steps[0].threshold == 6
    assert plan.materials['fuel_service']['carried_held'] == 2
    assert plan.materials['fuel_service']['acquisition_target'] == 4
    state.inventory['coal'] += 3
    state.factory['inventory_insertable']['coal'] = 0
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    planner.ledger = SupplyLedger.capture(state, data, reserved={'coal': 2})
    step = planner._fuel('utility:boiler', ()).steps[0]
    assert step.action == 'factory_insert'
    assert step.parameters['quantity'] == 4


def test_destination_capacity_limits_batch_and_full_destination_refuses():
    _, _, planner = boiler_fixture(headroom=5, burner_room=2)
    plan = planner._fuel('utility:boiler', ())
    assert plan.steps[0].parameters['quantity'] == 1
    assert plan.materials['fuel_service']['acquisition_target'] == 2
    state, _, planner = boiler_fixture(headroom=5, burner_room=0)
    before = deepcopy(state)
    with pytest.raises(ValueError, match='destination'):
        planner._fuel('utility:boiler', ())
    assert state == before
