"""Fresh actor headroom bounds only new boiler fuel pickups."""
import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from jev_factorio.planning.scheduling import RAW_TICKS_PER_ITEM
from test_boiler_fuel_service import boiler_state, observe_boiler_depletion


def planner_for(state, data, held=0):
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    if held:
        planner.ledger = SupplyLedger.capture(state, data, reserved={'coal': held})
    return planner


@pytest.mark.parametrize('capacity,pickup,target', [(3, 3, 4), (2, 2, 3), (None, 3, 4)])
def test_boiler_headroom_bounds_additional_pickup(capacity, pickup, target):
    state, data = boiler_state(fuel=1)
    state.inventory['coal'] = 1
    state.factory['inventory_insertable'] = None if capacity is None else {'coal': capacity}
    plan = planner_for(state, data)._fuel('utility:boiler', ())
    assert plan.steps[0].action == 'factory_gather'
    assert plan.steps[0].parameters['quantity'] == pickup
    assert plan.steps[0].threshold == target
    service = plan.materials['fuel_service']
    assert service['acquisition_target'] == target
    assert service['reserve'] == 0


def test_held_coal_is_added_once_to_absolute_target():
    state, data = boiler_state(fuel=1)
    state.inventory['coal'] = 3
    state.factory['inventory_insertable'] = {'coal': 3}
    plan = planner_for(state, data, held=2)._fuel('utility:boiler', ())
    assert plan.steps[0].parameters['quantity'] == 3
    assert plan.steps[0].threshold == 6
    service = plan.materials['fuel_service']
    assert (service['carried_spendable'], service['carried_held'], service['acquisition_target']) == (1, 2, 4)


def test_zero_space_transfers_spendable_stock_and_rejects_empty_stock():
    state, data = boiler_state(fuel=1)
    state.factory['inventory_insertable'] = {'coal': 0}
    state.inventory['coal'] = 1
    plan = planner_for(state, data)._fuel('utility:boiler', ())
    assert plan.steps[0].action == 'factory_insert'
    assert plan.steps[0].parameters['quantity'] == 1
    state.inventory['coal'] = 0
    with pytest.raises(ValueError, match='capacity'):
        planner_for(state, data)._fuel('utility:boiler', ())


def test_fresh_observation_after_partial_pickup_transfers_existing_stock():
    state, data = boiler_state(fuel=1)
    state.inventory['coal'] = 1
    state.factory['inventory_insertable'] = {'coal': 2}
    first = planner_for(state, data)._fuel('utility:boiler', ())
    assert first.steps[0].parameters['quantity'] == 2
    state.tick += 1
    state.inventory['coal'] = 3
    state.factory['inventory_insertable'] = {'coal': 0}
    second = planner_for(state, data)._fuel('utility:boiler', ())
    assert second.steps[0].action == 'factory_insert'
    assert second.steps[0].parameters['quantity'] == 3
    assert second.materials['fuel_service']['observed_tick'] == state.tick


def test_partial_pickup_lead_only_counts_new_coal_with_held_stock():
    state, data = boiler_state(fuel=1)
    state.factory['inventory_insertable'] = {'coal': 2}
    state.inventory['coal'] = 3
    plan = planner_for(state, data, held=2)._fuel('utility:boiler', ())
    assert plan.steps[0].parameters['quantity'] == 2
    assert plan.steps[0].threshold == 5
    lead = plan.materials['fuel_service']['lead_ticks_estimate']
    assert lead is not None

    state.inventory['coal'] = 0
    empty = planner_for(state, data)._fuel('utility:boiler', ())
    assert empty.steps[0].parameters['quantity'] == 2
    assert empty.materials['fuel_service']['lead_ticks_estimate'] == lead


def test_capped_reserve_and_lead_reflect_actual_pickup():
    state, data = boiler_state(fuel=1)
    state.factory['research'] = ''
    observe_boiler_depletion(state)
    state.inventory['coal'] = 1
    state.factory['inventory_insertable'] = {'coal': 4}
    plan = planner_for(state, data)._fuel('utility:boiler', ())
    service = plan.materials['fuel_service']
    assert plan.steps[0].parameters['quantity'] == 4
    assert service['acquisition_target'] == 5
    assert service['reserve'] == 1
    state.inventory['coal'] = 0
    state.factory['inventory_insertable'] = {'coal': 5}
    comparison = planner_for(state, data)._fuel('utility:boiler', ())
    assert comparison.materials['fuel_service']['acquisition_target'] == 5
    assert comparison.materials['fuel_service']['lead_ticks_estimate'] - service['lead_ticks_estimate'] == RAW_TICKS_PER_ITEM


def test_destination_capacity_limits_boiler_transfer():
    state, data = boiler_state(fuel=1)
    state.factory['entities']['utility:boiler']['fuel_insertable'] = {'coal': 2}
    state.inventory['coal'] = 4
    plan = planner_for(state, data)._fuel('utility:boiler', ())
    assert plan.steps[0].action == 'factory_insert'
    assert plan.steps[0].parameters['quantity'] == 2
    assert plan.materials['fuel_service']['combined_deficit'] == 2


def test_other_consumers_still_transfer_partial_stock_immediately():
    from jev_factorio.planning.fuel_service import service_plan
    from test_grouped_fuel_service import due_scenario

    state, data = due_scenario(1)
    state.factory['inventory_insertable'] = {'coal': 3}
    planner = planner_for(state, data)
    plan = service_plan(planner, 'input:inserter', 'recipe:iron-plate', (), planner._need)
    assert plan.steps[0].action == 'factory_insert'
    assert plan.steps[0].parameters['quantity'] == 1
