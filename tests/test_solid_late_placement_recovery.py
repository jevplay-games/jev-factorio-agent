"""Exercise late placement journals with the real Lua route and API doubles."""

import pytest

from test_solid_routes_lua import runtime


@pytest.mark.parametrize("interrupted_part", ["belt:2", "send"])
@pytest.mark.parametrize("return_lost", [False, True], ids=["receipt-retained", "return-lost"])
def test_late_placement_recovery(interrupted_part, return_lost):
    lua = runtime()
    lua.globals().interrupted_part = interrupted_part
    lua.globals().return_lost = return_lost
    lua.execute('''
        local row=offer()
        local expected={}
        local calls,inserters,belts=0,10,100
        local function remember(step)
            local part=storage.solid_routes.cells[row.route].parts[step.part]
            expected[step.part]={entity=part.entity,role=part.role,
                unit_number=part.unit_number,receipt=part.receipt}
        end
        local function check_prefix(cell)
            local n=0
            for key,saved in pairs(expected) do
                local part=cell.parts[key]
                assert(part and part.entity==saved.entity and part.role==saved.role
                    and part.role==row.route..":"..key
                    and part.unit_number==saved.unit_number
                    and part.entity.unit_number==saved.unit_number
                    and part.receipt==saved.receipt and part.receipt=="receipt:"..key
                    and part.paid==1 and campaign.entities[saved.role]==saved.entity)
                n=n+1
            end
            local actual=0
            for _ in pairs(cell.parts) do actual=actual+1 end
            assert(actual==n and paid_calls==calls
                and stock.inserter==inserters and stock["transport-belt"]==belts)
        end
        local function debit(step)
            calls=calls+1
            if step.name=="inserter" then inserters=inserters-1 else belts=belts-1 end
        end
        local index
        for i,step in ipairs(row.steps) do
            if step.part==interrupted_part then index=i;break end
            local p=args(row,step.part)
            campaign.prepare_solid_route(p);campaign.build_solid_route(p)
            debit(step);remember(step)
            check_prefix(storage.solid_routes.cells[row.route])
        end
        assert(index and index>1 and (interrupted_part~="send" or index==#row.steps))
        local step=row.steps[index]
        local p=args(row,step.part)
        campaign.prepare_solid_route(p)
        local cell=storage.solid_routes.cells[row.route]
        check_prefix(cell)
        if return_lost then
            lose_place_receipt=true
        else
            local fail_once=true
            setmetatable(campaign.entities,{__newindex=function(t,k,v)
                if fail_once then fail_once=false;error("registration interrupted") end
                rawset(t,k,v)
            end})
        end
        assert(not pcall(campaign.build_solid_route,p))
        debit(step)
        local placed=all_entities[#all_entities]
        local role=row.route..":"..step.part
        assert(placed.name==step.name and cell.parts[step.part]==nil
            and campaign.entities[role]==nil and cell.pending.part==step.part
            and cell.pending.receipt==p.receipt)
        check_prefix(cell)
        if return_lost then
            assert(cell.pending.phase=="dispatching")
            assert(not pcall(campaign.build_solid_route,p))
            for _=1,3 do
                local view=campaign.observe().solid_routes.routes[row.route]
                assert(cell.fault=="ambiguous_dispatch" and view.state=="fault"
                    and cell.pending.phase=="dispatching" and cell.parts[step.part]==nil
                    and campaign.entities[role]==nil and placed.valid)
                assert(not pcall(campaign.prepare_solid_route,p))
                assert(not pcall(campaign.build_solid_route,p))
                check_prefix(cell)
            end
        else
            assert(cell.pending.phase=="placed" and cell.pending.entity==placed
                and cell.pending.unit_number==placed.unit_number
                and cell.pending.after==cell.pending.before-1)
            for _=1,3 do
                local view=campaign.observe().solid_routes.routes[row.route]
                assert(not cell.fault and cell.pending==nil and view.state~="fault")
                local recovered=cell.parts[step.part]
                assert(recovered and recovered.entity==placed and recovered.role==role
                    and recovered.receipt==p.receipt and recovered.unit_number==placed.unit_number)
                if not expected[step.part] then remember(step) end
                check_prefix(cell)
                campaign.prepare_solid_route(p);campaign.build_solid_route(p)
                check_prefix(cell)
            end
            for i=index+1,#row.steps do
                local later=row.steps[i]
                local next_args=args(row,later.part)
                campaign.prepare_solid_route(next_args);campaign.build_solid_route(next_args)
                debit(later);remember(later);check_prefix(cell)
            end
            local view=campaign.observe().solid_routes.routes[row.route]
            assert(view.topology and view.state=="ready" and not cell.fault
                and cell.flow.received==0 and cell.flow.sent==0 and cell.flow.positive_samples==0)
            check_prefix(cell)
            for i=1,3 do
                pulse()
                assert(cell.flow.sent==i and cell.flow.received==i and cell.flow.positive_samples==i)
                check_prefix(cell)
            end
        end
    ''')
