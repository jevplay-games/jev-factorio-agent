"""Replan grouped fuel service as unrelated reservations change."""
from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.input_routes import InputRoutePlanner
from test_grouped_fuel_service import due_scenario


ROLES = ('input:inserter', 'input:drill')


def coal_total(state):
    return state.inventory['coal'] + sum(
        state.factory['entities'][role]['fuel']['coal'] for role in ROLES)


def decision(state, data, held=0):
    before = deepcopy(state)
    ledger = SupplyLedger.capture(state, data, reserved={'coal': held})
    # An acknowledged future output is forecast supply, not actor inventory.
    ledger.acknowledged_output['coal'] = 100
    assert ledger.forecast_stock()['coal'] == ledger.carried.get('coal', 0) + 100
    ledger_before = deepcopy(ledger)
    planner = InputRoutePlanner(data, state, 'rocket_launch')
    planner.ledger = ledger
    plan = planner._need('iron-plate', 10)
    assert state == before
    assert ledger == ledger_before
    return plan


def apply_insert(state, step, held=0):
    assert step.action == 'factory_insert'
    assert step.parameters['item'] == 'coal'
    count = step.parameters['quantity']
    assert count <= state.inventory['coal'] - held
    before = coal_total(state)
    state.inventory['coal'] -= count
    state.factory['entities'][step.parameters['role']]['fuel']['coal'] += count
    assert coal_total(state) == before


def info(plan, deficit, spendable, held):
    service = plan.materials['fuel_service']
    assert service['combined_deficit'] == deficit
    assert sum(row['deficit'] for row in service['consumers']) == deficit
    assert service['carried_spendable'] == spendable
    assert service['carried_held'] == held
    return plan.steps[0]


@pytest.mark.parametrize('held', [0, 2, 4])
def test_reservation_changes_after_first_refill(held):
    state, data = due_scenario()
    assert coal_total(state) == 2
    gather = decision(state, data)
    step = info(gather, 8, 0, 0)
    assert step.action == 'factory_gather' and step.parameters['quantity'] == 8
    # Apply the observed outcome of the combined gather, then the first verified refill.
    state.inventory['coal'] += 8
    assert coal_total(state) == 10
    first = decision(state, data)
    step = info(first, 8, 8, 0)
    assert step.parameters['role'] == 'input:inserter'
    assert step.parameters['quantity'] == 4
    apply_insert(state, step)
    assert state.inventory['coal'] == 4 and coal_total(state) == 10
    assert state.factory['entities']['input:inserter']['fuel']['coal'] == 5
    assert state.factory['entities']['input:drill']['fuel']['coal'] == 1

    # Compare the identical observation with no reservation before applying any plan.
    control = decision(state, data)
    control_step = info(control, 4, 4, 0)
    assert control_step.action == 'factory_insert'
    assert control_step.parameters['role'] == 'input:drill'
    assert control_step.parameters['quantity'] == 4

    planned = decision(state, data, held)
    step = info(planned, 4, 4 - held, held)
    if held == 4:
        assert step.action == 'factory_gather'
        assert step.parameters['quantity'] == 4
        assert step.threshold == 8
    else:
        assert step.action == 'factory_insert'
        assert step.parameters['role'] == 'input:drill'
        assert step.parameters['quantity'] == 4 - held
        apply_insert(state, step, held)
        assert state.inventory['coal'] == held and coal_total(state) == 10

    if held == 2:
        # A partially filled drill is above the service trigger despite its deficit.
        assert 5 - state.factory['entities']['input:drill']['fuel']['coal'] == 2
        waiting = decision(state, data, held)
        assert waiting.steps[0].action == 'factory_wait'
        assert 'fuel_service' not in waiting.materials
        # A later observation records two coal burned, making the drill due again.
        state.factory['entities']['input:drill']['fuel']['coal'] -= 2
        assert coal_total(state) + 2 == 10
        # The free balance was used; the remaining held balance cannot fund a transfer.
        blocked = decision(state, data, held)
        step = info(blocked, 4, 0, 2)
        assert step.action == 'factory_gather'
        assert step.parameters['quantity'] == 4 and step.threshold == 6
        # The same observation with no reservation can spend only the two still carried.
        released = decision(state, data)
        step = info(released, 4, 2, 0)
        assert step.action == 'factory_insert' and step.parameters['quantity'] == 2
        apply_insert(state, step)
    elif held == 4:
        released = decision(state, data)
        step = info(released, 4, 4, 0)
        assert step.action == 'factory_insert' and step.parameters['quantity'] == 4
        apply_insert(state, step)

    burned = 2 if held == 2 else 0
    assert state.inventory['coal'] == 0 and coal_total(state) + burned == 10
    assert state.factory['entities']['input:inserter']['fuel']['coal'] == 5
    assert state.factory['entities']['input:drill']['fuel']['coal'] == 5 - burned
    assert 5 - state.factory['entities']['input:drill']['fuel']['coal'] == burned
