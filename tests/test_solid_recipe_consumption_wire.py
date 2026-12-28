"""Exercise multi-unit ingredient accounting through the Python/Lua wire double."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as routes
from test_solid_route_wire import build_wire, wire


@pytest.mark.parametrize('empty_arrays', [False, True])
def test_multi_unit_crafts_count_each_delivery_once(empty_arrays):
    factory, state, lua, calls = wire(empty_arrays)
    # Set the supported deterministic recipe before the initial survey.
    lua.execute('target.recipe.ingredients[1].amount=3')
    row = build_wire(factory, state)
    parts = deepcopy(row['parts'])
    paid = lua.globals().paid_calls
    assert paid == len(row['steps']) == 4
    assert all(part['paid'] == 1 and part['receipt'] == 'wire:' + name
               for name, part in parts.items())
    assert not routes.flow_complete(row['route'], row['layout'], state)

    def observe(sent, samples, complete):
        factory.observe(state)
        observed = next(iter(routes.routes(state).values()))
        assert observed['parts'] == parts and lua.globals().paid_calls == paid
        assert sum('storage.campaign.build_solid_route(' in call for call in calls) == paid
        assert observed['state'] == 'ready' and observed['topology']
        assert observed['flow']['method'] == 'stoichiometric_balance'
        assert observed['flow']['sent'] == observed['flow']['received'] == sent
        assert observed['flow']['positive_samples'] == samples
        assert observed['flow']['unattributed_loss'] == 0
        assert routes.flow_complete(observed['route'], observed['layout'], state) is complete

    # Three delivered units enter the first craft; later deliveries remain in stock.
    lua.execute('source.output.values["iron-gear-wheel"]=17; target.crafting=true; game.tick=game.tick+60')
    observe(3, 1, False)
    lua.execute('source.output.values["iron-gear-wheel"]=16; target.input.values["iron-gear-wheel"]=1; game.tick=game.tick+60')
    observe(4, 2, False)
    lua.execute('source.output.values["iron-gear-wheel"]=14; target.input.values["iron-gear-wheel"]=3; game.tick=game.tick+60')
    observe(6, 3, True)

    # The first craft finishes and the next starts between observations. The
    # machine remains crafting, so its stock moves into the new in-flight craft.
    lua.execute('target.products_finished=1; target.input.values["iron-gear-wheel"]=0; game.tick=game.tick+60')
    observe(6, 3, True)
    lua.execute('source.output.values["iron-gear-wheel"]=11; target.input.values["iron-gear-wheel"]=3; game.tick=game.tick+60')
    observe(9, 4, True)
    # Finishing the second craft transfers its in-flight count to finished,
    # without counting those ingredients again.
    lua.execute('target.products_finished=2; target.crafting=false; game.tick=game.tick+60')
    observe(9, 4, True)


@pytest.mark.parametrize('empty_arrays', [False, True])
def test_multi_unit_craft_conservation_discrepancy_fails_closed(empty_arrays):
    factory, state, lua, calls = wire(empty_arrays)
    lua.execute('target.recipe.ingredients[1].amount=3')
    row = build_wire(factory, state)
    parts = deepcopy(row['parts'])
    paid = lua.globals().paid_calls
    assert paid == len(row['steps']) == 4
    # Three sent, but one in stock plus three in the craft claims four received.
    lua.execute('source.output.values["iron-gear-wheel"]=17; target.input.values["iron-gear-wheel"]=1; target.crafting=true; game.tick=game.tick+60')
    factory.observe(state)
    row = next(iter(routes.routes(state).values()))
    assert row['state'] == 'fault' and row['reason'] == 'identity_topology_or_balance_mismatch'
    assert row['flow'] == {} and not row['topology']
    assert not routes.flow_complete(row['route'], row['layout'], state)
    assert row['parts'] == parts and lua.globals().paid_calls == paid
    assert sum('storage.campaign.build_solid_route(' in call for call in calls) == paid
