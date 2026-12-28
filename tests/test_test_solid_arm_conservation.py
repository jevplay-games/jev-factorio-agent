"""In-flight conservation through the real Lua observer and Python wire adapter.

The fixture moves inventories explicitly; it does not simulate Factorio physics.
"""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as routes
from test_solid_route_wire import build_wire, wire


def paid_route():
    factory, state, lua, calls = wire()
    row = build_wire(factory, state)
    identity = deepcopy({key: row[key] for key in
                         ('route', 'layout', 'source', 'target', 'steps', 'parts')})
    paid = lua.globals().paid_calls
    assert paid == len(row['steps'])
    assert all(part['paid'] == 1 and part['receipt'] == 'wire:' + name
               for name, part in row['parts'].items())
    assert len({part['unit_number'] for part in row['parts'].values()}) == paid
    commands = sum('storage.campaign.build_solid_route(' in call for call in calls)
    assert commands == paid
    stock = (lua.globals().stock['inserter'], lua.globals().stock['transport-belt'])
    return factory, state, lua, calls, identity, paid, commands, stock


def check_paid(row, lua, calls, identity, paid, commands, stock):
    assert {key: row[key] for key in identity} == identity
    assert lua.globals().paid_calls == paid
    assert sum('storage.campaign.build_solid_route(' in call for call in calls) == commands
    assert (lua.globals().stock['inserter'], lua.globals().stock['transport-belt']) == stock


def observe(factory, state):
    factory.observe(state)
    return next(iter(routes.routes(state).values()))


@pytest.mark.parametrize('lane', [1, 2])
def test_single_delivery_tracks_each_arm_and_belt_lane(lane):
    factory, state, lua, calls, identity, paid, commands, stock = paid_route()
    row = observe(factory, state)
    initial_tick = row['flow']['last_positive_tick']
    assert (row['flow']['sent'], row['flow']['received'],
            row['flow']['positive_samples']) == (0, 0, 0)
    lua.globals().LANE = lane
    stages = [
        '''source.output.values[cell.item]=source.output.values[cell.item]-1
           cell.parts.send.entity.held_stack={valid_for_read=true,name=cell.item,count=1,quality={name="normal"}}''',
        '''cell.parts.send.entity.held_stack={valid_for_read=false}
           cell.parts["belt:1"].entity.lines[LANE].values[cell.item]=1''',
        '''cell.parts["belt:1"].entity.lines[LANE].values[cell.item]=nil
           cell.parts["belt:2"].entity.lines[LANE].values[cell.item]=1''',
        '''cell.parts["belt:2"].entity.lines[LANE].values[cell.item]=nil
           cell.parts.receive.entity.held_stack={valid_for_read=true,name=cell.item,count=1,quality={name="normal"}}''',
        '''cell.parts.receive.entity.held_stack={valid_for_read=false}
           target.input.values[cell.item]=(target.input.values[cell.item] or 0)+1''',
    ]
    for index, mutation in enumerate(stages):
        lua.execute('local cell=select(2,next(storage.solid_routes.cells)); ' + mutation + '; game.tick=game.tick+60')
        row = observe(factory, state)
        expected = (1, int(index == 4), int(index == 4))
        positive_tick = state.tick if index == 4 else initial_tick
        for _ in range(2):
            assert routes.current(row, state) and row['topology']
            assert (row['flow']['sent'], row['flow']['received'],
                    row['flow']['positive_samples']) == expected
            assert row['flow']['last_positive_tick'] == positive_tick
            assert not routes.flow_complete(row['route'], row['layout'], state)
            check_paid(row, lua, calls, identity, paid, commands, stock)
            row = observe(factory, state)
        # Re-observation at a later unchanged tick must not invent a sample.
        lua.execute('game.tick=game.tick+1')
        row = observe(factory, state)
        assert (row['flow']['sent'], row['flow']['received'],
                row['flow']['positive_samples'], row['flow']['last_positive_tick']) == (*expected, positive_tick)
        check_paid(row, lua, calls, identity, paid, commands, stock)


@pytest.mark.parametrize('arm', ['send', 'receive'])
@pytest.mark.parametrize('contamination', ['foreign', 'quality'])
def test_invalid_held_item_faults_without_flow_credit_or_payment(arm, contamination):
    factory, state, lua, calls, identity, paid, commands, stock = paid_route()
    lua.globals().ARM = arm
    lua.execute('''
        local cell=select(2,next(storage.solid_routes.cells))
        source.output.values[cell.item]=source.output.values[cell.item]-1
        cell.parts[ARM].entity.held_stack={valid_for_read=true,
            name=cell.item,count=1,quality={name="normal"}}
        game.tick=game.tick+60
    ''')
    row = observe(factory, state)
    assert routes.current(row, state) and row['topology']
    before = deepcopy(row['flow'])
    assert (before['sent'], before['received'], before['positive_samples']) == (1, 0, 0)
    check_paid(row, lua, calls, identity, paid, commands, stock)

    # Keep the pipeline count constant so only the held item can cause a fault.
    lua.globals().FOREIGN = contamination == 'foreign'
    lua.execute('''
        local cell=select(2,next(storage.solid_routes.cells))
        local stack=cell.parts[ARM].entity.held_stack
        if FOREIGN then stack.name="copper-plate" else stack.quality.name="rare" end
        game.tick=game.tick+60
    ''')
    for _ in range(2):
        row = observe(factory, state)
        assert row['state'] == 'fault' and not row['topology']
        assert row['flow'] == {} and not routes.current(row, state)
        assert not routes.flow_complete(row['route'], row['layout'], state)
        check_paid(row, lua, calls, identity, paid, commands, stock)
        # The native retained flow is not advanced by the rejected sample.
        native_flow = lua.eval('select(2,next(storage.solid_routes.cells)).flow')
        for key in ('sent', 'received', 'positive_samples', 'last_positive_tick'):
            assert native_flow[key] == before[key]
