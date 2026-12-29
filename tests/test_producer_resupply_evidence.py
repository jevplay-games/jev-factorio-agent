"""Malformed optional-service evidence must not displace useful work."""
from copy import deepcopy
import json

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.productive_work import producer_resupply, productive_work
from test_factory import machine, recipe
from test_productive_work import refill_state


@pytest.mark.parametrize('field,value', [('fuel', None), ('fuel', []), ('input', None), ('input', [])])
def test_malformed_maps_preserve_wait_and_other_valid_producers(field, value):
    data, state, planner, wait = refill_state()
    first = state.factory['entities']['recipe:iron-plate']
    first[field] = value
    before = deepcopy(state)
    assert productive_work(planner, wait) == wait
    assert state == before
    state.factory['entities']['recipe:z-second'] = machine(
        unit_number=18, recipe='iron-plate', fuel={'coal': 50}, input={}, crafting=False)
    service = producer_resupply(planner, wait)
    assert service.steps[0].parameters['role'] == 'recipe:z-second'
    assert service.steps[0].parameters['quantity'] == 20
    json.dumps(service.materials, allow_nan=False)


@pytest.mark.parametrize('value', [None, True, -1, float('nan'), float('inf'), '2'])
def test_bad_sibling_input_cannot_prove_batch_start(value):
    data, state, planner, wait = refill_state()
    data.recipes['iron-plate'] = recipe('iron-plate', {'iron-ore': 1, 'stone': 1}, 'smelting')
    state.factory['entities']['recipe:iron-plate']['input'] = {'stone': value}
    assert producer_resupply(planner, wait) is None
    gather = planner._plan('factory_gather', 'inventory', 'iron-ore', 70,
                           parameters={'resource': 'iron-ore', 'quantity': 50})
    assert productive_work(planner, gather) == gather


@pytest.mark.parametrize('position', [{'x': 1e308, 'y': 1e308}, {'x': -1e308, 'y': 0}])
def test_overflowed_travel_is_unknown_but_immediate_batch_remains(position):
    data, state, planner, wait = refill_state()
    state.player_position = (1e308, -1e308)
    source = state.factory['entities']['recipe:iron-plate']
    source.update(position=position, input={'iron-ore': 1}, crafting=True)
    assert producer_resupply(planner, wait) is None
    source.update(input={}, crafting=False)
    service = producer_resupply(planner, wait)
    assert service.materials['scheduling']['lead_ticks'] is None
    assert service.steps[0].parameters['quantity'] == 20
    json.dumps(service.materials, allow_nan=False)


def test_tiny_speed_is_unknown_and_reservations_remain_effective():
    data, state, planner, wait = refill_state()
    data.machines['stone-furnace']['speed'] = 1e-320
    source = state.factory['entities']['recipe:iron-plate']
    source.update(input={'iron-ore': 1}, crafting=True)
    assert producer_resupply(planner, wait) is None
    source.update(input={}, crafting=False)
    planner.ledger = SupplyLedger.capture(state, data, reserved={'iron-ore': 7})
    service = producer_resupply(planner, wait)
    assert service.steps[0].parameters['quantity'] == 13
    assert service.materials['scheduling']['coverage_ticks'] is None
    json.dumps(service.materials, allow_nan=False)


@pytest.mark.parametrize('fuel', [None, [], {'coal': None}, {'coal': True},
                                 {'coal': float('nan')}, {'coal': -1}, {'coal': '5'}])
def test_unknown_boiler_fuel_preserves_primary(fuel):
    data, state, planner, wait = refill_state()
    state.factory['entities']['utility:boiler'] = machine('boiler', fuel=fuel)
    assert productive_work(planner, wait) == wait
