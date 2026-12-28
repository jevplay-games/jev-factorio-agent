"""Foreign transport isolation against the real observer, using offline API doubles."""

import pytest

from test_solid_routes_lua import runtime


# Each entity is outside the paid footprint. Its transport relation, rather than
# a collision, is what makes the existing offer unsafe.
FOREIGN = {
    "endpoint_inserter": '''
        local e=entity("long-handed-inserter","inserter",8.5,-2.5,0.4)
        e.pickup_position={x=8.5,y=-4.5};e.drop_position={x=8.5,y=-0.5}
        e.pickup_target=nil;e.drop_target=target
    ''',
    "mining_drop": '''
        local e=entity("electric-mining-drill","mining-drill",3.5,-2.5,1.4)
        e.drop_position={x=3.5,y=-0.5};e.drop_target=nil
    ''',
    "joining_belt": '''
        local e=entity("transport-belt","transport-belt",3.5,-1.5,0.4)
        e.direction=8
    ''',
    "endpoint_loader": '''
        entity("loader","loader",7.5,3.5,0.4)
    ''',
}


@pytest.mark.parametrize("kind", FOREIGN)
@pytest.mark.parametrize("prepared", [False, True], ids=["prepare", "build"])
def test_foreign_transport_refused_before_payment(kind, prepared):
    lua = runtime()
    lua.execute('row=offer(); command=args(row)')
    if prepared:
        lua.execute('campaign.prepare_solid_route(command)')
    lua.execute(FOREIGN[kind])
    lua.globals().PREPARED = prepared
    lua.execute('''
        local action=PREPARED and campaign.build_solid_route or campaign.prepare_solid_route
        local ok,err=pcall(action,command)
        assert(not ok and tostring(err):find("Foreign",1,true))
        assert(paid_calls==0 and stock.inserter==10 and stock["transport-belt"]==100)
        if PREPARED then
            local cell=storage.solid_routes.cells[row.route]
            assert(cell.pending.phase=="prepared" and next(cell.parts)==nil)
        else
            assert(next(storage.solid_routes.cells)==nil)
        end
        for _,s in ipairs(row.steps) do
            assert(surface.can_place_entity{name=s.name,position=s.position})
        end
    ''')


@pytest.mark.parametrize("kind", FOREIGN)
@pytest.mark.parametrize("complete", [False, True], ids=["paid-prefix", "connected"])
def test_foreign_transport_faults_retained_route_without_new_attribution(kind, complete):
    lua = runtime()
    if complete:
        lua.execute('''
            cell=build_all();pulse();pulse();pulse()
            assert(cell.flow.sent==3 and cell.flow.received==3 and cell.flow.positive_samples==3)
            row=offer();command=args(row,"send")
        ''')
    else:
        lua.execute('''
            row=offer();local first=args(row)
            campaign.prepare_solid_route(first);campaign.build_solid_route(first)
            cell=storage.solid_routes.cells[row.route];command=args(row,row.steps[2].part)
        ''')
    lua.execute('''
        saved_parts={};saved_roles={};saved_registry={}
        for role,e in pairs(campaign.entities) do saved_registry[role]=e end
        for part,p in pairs(cell.parts) do
            saved_parts[part]={entity=p.entity,role=p.role,unit=p.unit_number,receipt=p.receipt}
            saved_roles[p.role]=campaign.entities[p.role]
        end
        before_paid=paid_calls;before_inserters=stock.inserter;before_belts=stock["transport-belt"]
        before_flow=cell.flow and cell.flow.received
        before_sent=cell.flow and cell.flow.sent
    ''')
    lua.execute(FOREIGN[kind])
    lua.execute('''
        -- A balanced inventory change would have counted as a new delivery on
        -- the clean connected route. It must not be sampled after ambiguity.
        if cell.parts.send then
            source.output.values[cell.item]=source.output.values[cell.item]-1
            target.input.values[cell.item]=(target.input.values[cell.item] or 0)+1
        end
        game.tick=game.tick+60
        local snapshot=campaign.observe().solid_routes
        local observed=snapshot.routes[row.route]
        assert(observed.state=="fault" and not observed.topology)
        assert(observed.reason=="identity_topology_or_balance_mismatch" and next(observed.flow)==nil)
        assert(cell.flow==nil or (cell.flow.received==before_flow and cell.flow.sent==before_sent))
        assert(not pcall(campaign.prepare_solid_route,command))
        assert(not pcall(campaign.build_solid_route,command))
        local again=campaign.observe().solid_routes
        local count=0;for id,_ in pairs(again.routes) do count=count+1;assert(id==row.route) end
        assert(count==1 and again.routes[row.route].state=="fault")
        assert(paid_calls==before_paid and stock.inserter==before_inserters and stock["transport-belt"]==before_belts)
        assert(cell.pending==nil)
        for role,e in pairs(campaign.entities) do assert(saved_registry[role]==e) end
        for role,e in pairs(saved_registry) do assert(campaign.entities[role]==e) end
        local n=0;for part,p in pairs(cell.parts) do
            n=n+1;local old=saved_parts[part]
            assert(old and p.entity==old.entity and p.role==old.role and p.unit_number==old.unit
                and p.receipt==old.receipt and p.paid==1 and campaign.entities[p.role]==saved_roles[p.role])
        end
        local expected=0;for _ in pairs(saved_parts) do expected=expected+1 end
        assert(n==expected)
    ''')


@pytest.mark.parametrize("nearby", [False, True], ids=["clean", "noninterfering-inserter"])
def test_clean_and_nearby_noninterfering_routes_support_flow(nearby):
    lua = runtime()
    if nearby:
        lua.execute('''
            local e=entity("inserter","inserter",3.5,-3.5,0.4)
            e.pickup_position={x=3.5,y=-4.5};e.drop_position={x=3.5,y=-2.5}
            e.pickup_target=nil;e.drop_target=nil
        ''')
    lua.execute('''
        local cell=build_all();pulse();pulse();pulse()
        local row=campaign.observe().solid_routes.routes[cell.route]
        assert(row.state=="ready" and row.topology and row.reason=="observing_flow")
        assert(row.flow.sent==3 and row.flow.received==3 and row.flow.positive_samples==3)
        assert(paid_calls==4 and stock.inserter==8 and stock["transport-belt"]==98)
    ''')
