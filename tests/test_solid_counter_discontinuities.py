"""Offline Python/Lua wire coverage; inventory changes are engine API doubles."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as routes
from jev_factorio.planning.solid_routes import candidates
from test_solid_route_wire import build_wire, wire


def observed(state):
    rows = routes.routes(state)
    assert len(rows) == 1
    return next(iter(rows.values()))


def start_flow(empty_arrays=False, fuel=False):
    factory, state, lua, calls = wire(empty_arrays=empty_arrays, fuel=fuel)
    # Nonzero baselines let the rollback tests decrease each counter while
    # retaining valid, nonnegative native values.
    lua.execute('source.products_finished=5; target.products_finished=5')
    state.inventory.update({'inserter': 10, 'transport-belt': 100})
    factory.observe(state)
    assert len(candidates(state, 'rocket_launch')) == 1
    row = build_wire(factory, state)
    parts = deepcopy(row['parts'])
    assert len(parts) == len(row['steps']) == lua.globals().paid_calls
    assert len({part['unit_number'] for part in parts.values()}) == len(parts)
    assert all(part['paid'] == 1 and part['receipt'] == 'wire:' + name
               for name, part in parts.items())
    for count in range(1, 4):
        lua.execute('''
            local cell=select(2,next(storage.solid_routes.cells))
            source.output.values[cell.item]=source.output.values[cell.item]-1
            local destination=cell.target.inventory=="fuel" and target.fuel or target.input
            destination.values[cell.item]=(destination.values[cell.item] or 0)+1
            game.tick=game.tick+60
        ''')
        factory.observe(state)
        row = observed(state)
        assert row['flow']['sent'] == row['flow']['received'] == count
        assert row['flow']['positive_samples'] == count
    assert routes.flow_complete(row['route'], row['layout'], state)
    assert candidates(state, 'rocket_launch') == []
    return factory, state, lua, calls, parts


def assert_no_rebuild(state, row, lua, calls, parts, paid, commands):
    assert row['parts'] == parts
    assert lua.globals().paid_calls == paid
    assert sum('storage.campaign.build_solid_route(' in call for call in calls) == commands
    before = len(calls)
    assert candidates(state, 'rocket_launch') == []
    for step in row['steps']:
        assert not routes.allowed({'route': row['route'], 'layout': row['layout'],
                                   'part': step['part'], 'receipt': 'another-payment'}, state)
    assert len(calls) == before


@pytest.mark.parametrize('empty_arrays', [False, True])
@pytest.mark.parametrize('mutation,restore', [
    ('source.products_finished=4; game.tick=game.tick+60',
     'source.products_finished=5; game.tick=game.tick+60'),
    ('target.products_finished=4; game.tick=game.tick+60',
     'target.products_finished=5; game.tick=game.tick+60'),
    ('game.tick=game.tick-1', 'game.tick=game.tick+61'),
    ('target.input.values["iron-gear-wheel"]=4',
     'target.input.values["iron-gear-wheel"]=3; game.tick=game.tick+60'),
], ids=['source-counter', 'consumption-counter', 'tick-regression', 'same-tick-stock'])
def test_fault_survives_restored_accounting(empty_arrays, mutation, restore):
    factory, state, lua, calls, parts = start_flow(empty_arrays)
    paid = lua.globals().paid_calls
    commands = sum('storage.campaign.build_solid_route(' in call for call in calls)
    assert commands == paid
    previous_calls = len(calls)
    lua.execute(mutation)
    factory.observe(state)
    assert len(calls) == previous_calls + 1
    row = observed(state)
    assert row['state'] == 'fault'
    assert row['reason'] == 'identity_topology_or_balance_mismatch'
    assert not row['topology'] and row['flow'] == {}
    assert not routes.current(row, state)
    assert not routes.flow_complete(row['route'], row['layout'], state)
    assert_no_rebuild(state, row, lua, calls, parts, paid, commands)

    previous_calls = len(calls)
    lua.execute(restore)
    factory.observe(state)
    assert len(calls) == previous_calls + 1
    restored = observed(state)
    assert restored['state'] == 'fault' and restored['reason'] == row['reason']
    assert restored['flow'] == {} and not restored['topology']
    assert not routes.flow_complete(restored['route'], restored['layout'], state)
    assert_no_rebuild(state, restored, lua, calls, parts, paid, commands)


@pytest.mark.parametrize('fuel', [False, True])
def test_same_tick_stable_reads_preserve_productive_flow(fuel):
    factory, state, lua, calls, parts = start_flow(fuel=fuel)
    original = deepcopy(observed(state))
    paid = lua.globals().paid_calls
    commands = sum('storage.campaign.build_solid_route(' in call for call in calls)
    for _ in range(2):
        before = len(calls)
        factory.observe(state)
        assert len(calls) == before + 1
        row = observed(state)
        assert row == original
        assert routes.flow_complete(row['route'], row['layout'], state)
        assert_no_rebuild(state, row, lua, calls, parts, paid, commands)


def test_craft_start_and_completion_preserve_consumption_accounting():
    factory, state, lua, calls, parts = start_flow()
    paid = lua.globals().paid_calls
    commands = sum('storage.campaign.build_solid_route(' in call for call in calls)
    # A craft starts by consuming one input; completion replaces the in-flight
    # increment with products_finished, so total accounted consumption is stable.
    lua.execute('''
        target.input.values["iron-gear-wheel"]=2
        target.crafting=true; game.tick=game.tick+60
    ''')
    factory.observe(state)
    started = observed(state)
    assert started['state'] == 'ready' and started['reason'] == 'observing_flow'
    assert started['flow']['sent'] == started['flow']['received'] == 3
    assert routes.flow_complete(started['route'], started['layout'], state)
    assert_no_rebuild(state, started, lua, calls, parts, paid, commands)
    lua.execute('target.crafting=false; target.products_finished=6; game.tick=game.tick+60')
    factory.observe(state)
    completed = observed(state)
    assert completed['state'] == 'ready' and completed['reason'] == 'observing_flow'
    assert completed['flow']['sent'] == completed['flow']['received'] == 3
    assert routes.flow_complete(completed['route'], completed['layout'], state)
    assert_no_rebuild(state, completed, lua, calls, parts, paid, commands)
