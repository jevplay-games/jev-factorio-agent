"""Offline power-return observations against the real solid-route Lua extension.

The fixture models inventory transitions explicitly; it does not simulate belt physics.
"""

import pytest

from test_solid_routes_lua import runtime


SETUP = r'''
    cell=build_all()
    pulse();pulse();pulse()
    assert(not cell.fault and cell.reason=="observing_flow")
    assert(cell.flow.sent==3 and cell.flow.received==3 and cell.flow.positive_samples==3)
    assert(source.output.values[cell.item]==17 and target.input.values[cell.item]==3)
    saved_positive_tick=cell.flow.last_positive_tick
    saved_parts={}
    for name,part in pairs(cell.parts) do
        saved_parts[name]={entity=part.entity,unit=part.unit_number,role=part.role,
                           receipt=part.receipt,paid=part.paid}
    end
    function assert_paid_unchanged()
        local count=0
        for name,part in pairs(cell.parts) do
            local saved=saved_parts[name];assert(saved)
            assert(part.entity==saved.entity and part.entity.unit_number==saved.unit
                and part.unit_number==saved.unit and part.role==saved.role
                and part.receipt==saved.receipt and part.paid==saved.paid and part.paid==1)
            assert(campaign.entities[part.role]==part.entity)
            count=count+1
        end
        assert(count==4 and paid_calls==4 and not cell.pending)
        assert(stock.inserter==8 and stock["transport-belt"]==98)
    end
    function assert_stationary()
        assert(source.output.values[cell.item]==17 and target.input.values[cell.item]==3)
        assert(cell.flow.sent==3 and cell.flow.received==3 and cell.flow.positive_samples==3)
        assert(cell.flow.last_positive_tick==saved_positive_tick)
        assert_paid_unchanged()
    end
    assert_paid_unchanged()
'''


@pytest.mark.parametrize("unpowered", ["send", "receive", "both"])
def test_power_return_preserves_paid_route_and_counts_only_real_transfers(unpowered):
    lua = runtime()
    lua.execute(SETUP)
    if unpowered in ("send", "both"):
        lua.execute('cell.parts.send.entity.energy=0')
    if unpowered in ("receive", "both"):
        lua.execute('cell.parts.receive.entity.energy=0')
    lua.execute(r'''
        for i=1,4 do
            game.tick=game.tick+180
            local row=campaign.observe().solid_routes.routes[cell.route]
            assert(not cell.fault and cell.reason=="no_power")
            assert(row.state=="ready" and row.topology and row.reason=="no_power")
            assert(row.flow.last_tick==game.tick and row.flow.last_positive_tick==saved_positive_tick)
            assert_stationary()
        end
        cell.parts.send.entity.energy=100;cell.parts.receive.entity.energy=100
        game.tick=game.tick+60
        local row=campaign.observe().solid_routes.routes[cell.route]
        assert(not cell.fault and row.reason=="observing_flow" and row.topology)
        assert_stationary() -- power and time alone do not add flow
        pulse();pulse()
        assert(not cell.fault and cell.reason=="observing_flow")
        assert(cell.flow.sent==5 and cell.flow.received==5 and cell.flow.positive_samples==5)
        assert(source.output.values[cell.item]==15 and target.input.values[cell.item]==5)
        assert_paid_unchanged()
    ''')


def test_power_return_does_not_clear_changed_receiver_topology():
    lua = runtime()
    lua.execute(SETUP)
    lua.execute(r'''
        cell.parts.receive.entity.energy=0
        game.tick=game.tick+180;campaign.observe()
        assert(not cell.fault and cell.reason=="no_power")
        assert_stationary()
        cell.parts.receive.entity.drop_target=source
        game.tick=game.tick+180
        local row=campaign.observe().solid_routes.routes[cell.route]
        assert(cell.fault=="identity_topology_or_balance_mismatch")
        assert(row.state=="fault" and not row.topology and next(row.flow)==nil)
        assert_stationary()
        cell.parts.receive.entity.energy=100
        cell.parts.receive.entity.drop_target=target
        for i=1,3 do
            game.tick=game.tick+180
            row=campaign.observe().solid_routes.routes[cell.route]
            assert(cell.fault=="identity_topology_or_balance_mismatch")
            assert(row.state=="fault" and not row.topology and next(row.flow)==nil)
            assert_stationary()
        end
    ''')
