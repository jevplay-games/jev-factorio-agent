"""Recipe qualification across the real Lua/adapter wire, using offline doubles."""
from copy import deepcopy

import pytest
from lupa.lua52 import LuaError

from jev_factorio import solid_routes as routes
from test_solid_route_wire import build_wire, wire


DRIFTS = [
    pytest.param('source.recipe.products[1].amount_min=1', id='variable-source-output'),
    pytest.param('target.productivity_bonus=0.1', id='target-productivity'),
    pytest.param('target.get_module_inventory=function() return inv({["speed-module"]=1}) end',
                 id='occupied-module-inventory'),
]


def row_of(state):
    return next(iter(routes.routes(state).values()))


def command(row, part):
    return {'route': row['route'], 'layout': row['layout'],
            'part': part, 'receipt': 'wire:' + part}


def inventory(lua):
    return (lua.globals().stock['inserter'], lua.globals().stock['transport-belt'],
            lua.globals().paid_calls)


def identities(state, row):
    entities = state.factory['entities']
    return [(entities[row[key]['role']]['unit_number'], entities[row[key]['role']]['name'],
             entities[row[key]['role']]['recipe']) for key in ('source', 'target')]


def deliver(lua, factory, state):
    lua.execute('''
        source.output.values["iron-gear-wheel"]=source.output.values["iron-gear-wheel"]-1
        target.input.values["iron-gear-wheel"]=(target.input.values["iron-gear-wheel"] or 0)+1
        game.tick=game.tick+60
    ''')
    factory.observe(state)


@pytest.mark.parametrize('mutation', DRIFTS)
def test_drift_before_payment_rejects_stale_offer(mutation):
    factory, state, lua, calls = wire()
    factory.observe(state)
    offer = row_of(state)
    original_identity = identities(state, offer)
    before = inventory(lua)
    lua.execute(mutation + ';game.tick=game.tick+1')
    factory.observe(state)
    assert routes.routes(state) == {}
    assert identities(state, offer) == original_identity
    assert state.factory['solid_routes']['diagnostics'][0]['state'] == 'unavailable'
    start = len(calls)
    with pytest.raises(LuaError):
        factory.execute(routes.COMMAND, command(offer, offer['steps'][0]['part']))
    assert 'approach' not in calls[start:]
    assert inventory(lua) == before == (10, 100, 0)
    assert lua.eval('next(storage.solid_routes.cells)==nil')


@pytest.mark.parametrize('mutation', DRIFTS + [pytest.param(None, id='unchanged')])
def test_drift_after_paid_prefix_blocks_further_construction(mutation):
    factory, state, lua, calls = wire()
    factory.observe(state)
    offer = row_of(state)
    factory.execute(routes.COMMAND, command(offer, offer['steps'][0]['part']))
    factory.observe(state)
    paid = row_of(state)
    before = inventory(lua)
    original_identity = identities(state, paid)
    parts = deepcopy(paid['parts'])
    assert before == (9, 100, 1)
    assert parts['receive']['receipt'] == 'wire:receive' and parts['receive']['paid'] == 1
    lua.execute((mutation + ';' if mutation else '') + 'game.tick=game.tick+1')
    factory.observe(state)
    observed = row_of(state)
    assert identities(state, observed) == original_identity
    assert observed['parts'] == parts and inventory(lua) == before
    assert not routes.flow_complete(paid['route'], paid['layout'], state)
    next_part = paid['steps'][1]['part']
    if mutation:
        assert observed['state'] == 'fault' and not routes.current(observed, state)
        start = len(calls)
        with pytest.raises(LuaError):
            factory.execute(routes.COMMAND, command(paid, next_part))
        assert 'approach' not in calls[start:]
        factory.observe(state)
        assert row_of(state)['parts'] == parts and inventory(lua) == before
    else:
        assert observed['state'] == 'building' and routes.current(observed, state)
        factory.execute(routes.COMMAND, command(paid, next_part))
        factory.observe(state)
        assert len(row_of(state)['parts']) == 2 and inventory(lua) == (9, 99, 2)


@pytest.mark.parametrize('mutation', DRIFTS + [pytest.param(None, id='unchanged')])
def test_drift_invalidates_established_flow_and_retains_payments(mutation):
    factory, state, lua, calls = wire()
    paid = build_wire(factory, state)
    for _ in range(3):
        deliver(lua, factory, state)
    established = row_of(state)
    assert routes.flow_complete(paid['route'], paid['layout'], state)
    assert established['flow']['sent'] == established['flow']['received'] == 3
    original_identity = identities(state, established)
    parts = deepcopy(established['parts'])
    before = inventory(lua)
    assert before == (8, 98, 4)
    assert all(part['paid'] == 1 and part['receipt'] == 'wire:' + name
               for name, part in parts.items())
    lua.execute((mutation + ';' if mutation else '') + 'game.tick=game.tick+1')
    factory.observe(state)
    observed = row_of(state)
    assert identities(state, observed) == original_identity
    assert observed['parts'] == parts and inventory(lua) == before
    if mutation:
        assert observed['state'] == 'fault' and not routes.current(observed, state)
        assert not observed['topology'] and observed['flow'] == {}
        assert not routes.flow_complete(paid['route'], paid['layout'], state)
        start = len(calls)
        with pytest.raises(LuaError):
            factory.execute(routes.COMMAND, command(paid, paid['steps'][0]['part']))
        assert 'approach' not in calls[start:]
        factory.observe(state)
        assert row_of(state)['parts'] == parts and inventory(lua) == before
    else:
        assert routes.current(observed, state) and observed['topology']
        assert routes.flow_complete(paid['route'], paid['layout'], state)
        assert observed['flow']['sent'] == observed['flow']['received'] == 3
