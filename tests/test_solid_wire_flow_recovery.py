"""Python and bundled Lua observations with API doubles, not game physics."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as routes
from test_solid_route_wire import build_wire, wire


def identity(row):
    return deepcopy({key: row[key] for key in (
        'route', 'layout', 'source', 'target', 'steps', 'parts',
    )})


@pytest.mark.parametrize('empty_arrays', [False, True])
@pytest.mark.parametrize('fuel', [False, True])
def test_paid_wire_flow_stalls_and_recovers(empty_arrays, fuel):
    factory, state, lua, calls = wire(empty_arrays, fuel)
    row = build_wire(factory, state)
    baseline = identity(row)
    paid = lua.globals().paid_calls
    assert paid == len(row['steps'])
    assert all(part['paid'] == 1 and part['receipt'] == 'wire:' + name
               for name, part in row['parts'].items())
    assert len({part['unit_number'] for part in row['parts'].values()}) == paid
    paid_commands = sum('storage.campaign.build_solid_route(' in call for call in calls)
    assert paid_commands == paid

    def observe(reason, complete):
        factory.observe(state)
        observed = next(iter(routes.routes(state).values()))
        assert identity(observed) == baseline
        assert lua.globals().paid_calls == paid
        assert sum('storage.campaign.build_solid_route(' in call for call in calls) == paid_commands
        assert routes.current(observed, state) and observed['topology']
        assert observed['reason'] == reason
        assert routes.flow_complete(observed['route'], observed['layout'], state) is complete
        return observed

    def deliver():
        lua.execute('''
            local cell=select(2,next(storage.solid_routes.cells))
            source.output.values[cell.item]=source.output.values[cell.item]-1
            local destination=cell.target.inventory=="fuel" and target.fuel or target.input
            destination.values[cell.item]=(destination.values[cell.item] or 0)+1
            game.tick=game.tick+60
        ''')

    assert not routes.flow_complete(row['route'], row['layout'], state)
    for count in range(1, 4):
        deliver()
        row = observe('observing_flow', count == 3)
        assert row['flow']['sent'] == row['flow']['received'] == count
        assert row['flow']['positive_samples'] == count

    lua.execute('''
        local cell=select(2,next(storage.solid_routes.cells))
        cell.parts.send.entity.energy=0; game.tick=game.tick+60
    ''')
    row = observe('no_power', False)
    assert row['flow']['received'] == 3
    lua.execute('''
        local cell=select(2,next(storage.solid_routes.cells))
        cell.parts.send.entity.energy=100
        local destination=cell.target.inventory=="fuel" and target.fuel or target.input
        destination.capacity=0; game.tick=game.tick+60
    ''')
    row = observe('backpressure', False)
    last_positive = row['flow']['last_positive_tick']
    for _ in range(routes.MAX_FLOW_IDLE_TICKS // 60 + 1):
        lua.execute('game.tick=game.tick+60')
        row = observe('backpressure', False)
        assert row['flow']['received'] == row['flow']['sent'] == 3
        assert row['flow']['last_positive_tick'] == last_positive
    assert row['flow']['last_tick'] - last_positive > routes.MAX_FLOW_IDLE_TICKS

    lua.execute('''
        local cell=select(2,next(storage.solid_routes.cells))
        local destination=cell.target.inventory=="fuel" and target.fuel or target.input
        destination.capacity=200; game.tick=game.tick+60
    ''')
    row = observe('observing_flow', False)
    assert row['flow']['received'] == 3 and row['flow']['last_positive_tick'] == last_positive
    deliver()
    row = observe('observing_flow', True)
    assert row['flow']['sent'] == row['flow']['received'] == 4
    assert row['flow']['positive_samples'] == 4
    assert row['flow']['last_positive_tick'] == state.tick


@pytest.mark.parametrize('fuel', [False, True])
def test_world_ticks_alone_do_not_refresh_observed_flow(fuel):
    factory, state, lua, calls = wire(fuel=fuel)
    row = build_wire(factory, state)
    baseline = identity(row)
    paid = lua.globals().paid_calls
    for _ in range(3):
        lua.execute('''
            local cell=select(2,next(storage.solid_routes.cells))
            source.output.values[cell.item]=source.output.values[cell.item]-1
            local destination=cell.target.inventory=="fuel" and target.fuel or target.input
            destination.values[cell.item]=(destination.values[cell.item] or 0)+1
            game.tick=game.tick+60
        ''')
        factory.observe(state)
    row = next(iter(routes.routes(state).values()))
    assert routes.flow_complete(row['route'], row['layout'], state)
    flow = deepcopy(row['flow'])
    call_count = len(calls)
    lua.execute(f'game.tick=game.tick+{routes.MAX_FLOW_IDLE_TICKS + 1}')
    # An old snapshot still describes its own observation, not the advanced world.
    assert len(calls) == call_count and row['flow'] == flow
    assert identity(row) == baseline and lua.globals().paid_calls == paid
    assert routes.flow_complete(row['route'], row['layout'], state)
    factory.observe(state)
    row = next(iter(routes.routes(state).values()))
    assert identity(row) == baseline and lua.globals().paid_calls == paid
    assert sum('storage.campaign.build_solid_route(' in call for call in calls) == paid
    assert routes.current(row, state) and row['topology'] and row['reason'] == 'observing_flow'
    assert row['flow']['received'] == row['flow']['sent'] == 3
    assert row['flow']['positive_samples'] == 3
    assert row['flow']['last_positive_tick'] == flow['last_positive_tick']
    assert not routes.flow_complete(row['route'], row['layout'], state)
