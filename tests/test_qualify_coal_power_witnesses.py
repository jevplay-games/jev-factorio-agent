from copy import deepcopy

import pytest

from coal_supply_fixtures import fixture, full, paid_source
from jev_factorio import coal_supply as coal
from jev_factorio.planning.coal_supply import candidates


def network_one(state):
    rows = coal.sources(state)
    assert set(rows) == {'alpha', 'beta'}
    for row in rows.values():
        power = row['power']
        power['network_id'] = 1
        for key in ('pole_role', 'witness_role'):
            state.factory['entities'][power[key]]['electric_network_id'] = 1
    return rows


def change_network(state, branch, role, value):
    power = state.factory['coal_supply']['sources'][branch]['power']
    entity = state.factory['entities'][power[role]]
    if value is None:
        del entity['electric_network_id']
    else:
        entity['electric_network_id'] = value
    return entity


@pytest.mark.parametrize('branch', ['alpha', 'beta'])
@pytest.mark.parametrize('role', ['pole_role', 'witness_role'])
@pytest.mark.parametrize('value', [True, 1.0, None, 2], ids=['bool', 'float', 'missing', 'different'])
def test_bad_live_network_denies_construction_and_recovers(branch, role, value):
    state = fixture()
    network_one(state)
    first = candidates(state, 'iron_smelting')[0].steps[0].parameters
    assert coal.allowed(first, state)
    paid_source(state, first)
    parameters = candidates(state, 'iron_smelting')[0].steps[0].parameters
    assert coal.allowed(parameters, state)
    paid = deepcopy(state.factory['coal_supply']['sources'])
    inventory = deepcopy(state.inventory)
    routes = deepcopy(state.factory['solid_routes'])
    entity = change_network(state, branch, role, value)
    damaged = deepcopy(state.factory)
    assert not coal.allowed(parameters, state)
    assert state.factory == damaged and state.inventory == inventory
    entity['electric_network_id'] = 1
    assert coal.allowed(parameters, state)
    assert state.factory['coal_supply']['sources'] == paid
    assert state.factory['solid_routes'] == routes and state.inventory == inventory


@pytest.mark.parametrize('branch', ['alpha', 'beta'])
@pytest.mark.parametrize('role', ['pole_role', 'witness_role'])
@pytest.mark.parametrize('value', [True, 1.0, None, 2], ids=['bool', 'float', 'missing', 'different'])
def test_bad_live_network_denies_flow_and_recovers(branch, role, value):
    state = full()
    rows = network_one(state)
    assert coal.flow_complete(state)
    paid = {target: coal.commitment(row) for target, row in rows.items()}
    inventory = deepcopy(state.inventory)
    routes = deepcopy(state.factory['solid_routes'])
    entity = change_network(state, branch, role, value)
    damaged = deepcopy(state.factory)
    assert not coal.flow_complete(state)
    assert state.factory == damaged and state.inventory == inventory
    entity['electric_network_id'] = 1
    assert coal.flow_complete(state)
    assert {target: coal.commitment(row) for target, row in rows.items()} == paid
    assert state.factory['solid_routes'] == routes and state.inventory == inventory


def test_energy_evidence_only_required_when_energized():
    state = fixture()
    row = network_one(state)['alpha']
    witness = state.factory['entities'][row['power']['witness_role']]
    witness.pop('energy', None)
    assert not coal.current(row, state)
    row['power']['energized'] = False
    assert coal.current(row, state)
    assert not coal.allowed(candidates(fixture(), 'iron_smelting')[0].steps[0].parameters, state)
