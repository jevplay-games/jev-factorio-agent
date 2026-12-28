"""Exercise recipe identity against the real Lua module and runtime doubles."""
import pytest

from test_solid_routes_lua import runtime


@pytest.mark.parametrize("recipe,duplicate", [
    ("target", '{type="item",name="iron-gear-wheel",amount=3}'),
    ("target", '{type="item",name="copper-plate",amount=4}'),
    ("source", '{type="item",name="iron-plate",amount=5}'),
])
def test_duplicate_ingredients_never_offer_a_route(recipe, duplicate):
    runtime().execute(f'''
        table.insert({recipe}.recipe.ingredients, {duplicate})
        local observation=campaign.observe().solid_routes
        assert(next(observation.routes)==nil and observation.diagnostics[1].state=="unavailable")
        assert(paid_calls==0 and next(storage.solid_routes.cells)==nil)
    ''')


@pytest.mark.parametrize("recipe,duplicate", [
    ("target", '{type="item",name="iron-gear-wheel",amount=3}'),
    ("source", '{type="item",name="iron-plate",amount=5}'),
])
def test_drift_after_preparation_stops_placement(recipe, duplicate):
    runtime().execute(f'''
        local row=offer();local p=args(row);campaign.prepare_solid_route(p)
        local cell=storage.solid_routes.cells[row.route]
        table.insert({recipe}.recipe.ingredients, {duplicate})
        assert(not pcall(campaign.build_solid_route,p))
        assert(paid_calls==0 and cell.pending.phase=="prepared" and next(cell.parts)==nil)
        campaign.observe();assert(cell.fault and not cell.flow and paid_calls==0)
    ''')


@pytest.mark.parametrize("recipe,duplicate", [
    ("target", '{type="item",name="iron-gear-wheel",amount=3}'),
    ("source", '{type="item",name="iron-plate",amount=5}'),
])
def test_drift_after_paid_prefix_retains_ownership(recipe, duplicate):
    runtime().execute(f'''
        local row=offer();local first=args(row)
        campaign.prepare_solid_route(first);campaign.build_solid_route(first)
        local cell=storage.solid_routes.cells[row.route];local paid=cell.parts.receive
        local next_args=args(row,row.steps[2].part)
        table.insert({recipe}.recipe.ingredients, {duplicate})
        assert(not pcall(campaign.prepare_solid_route,next_args))
        campaign.observe()
        assert(cell.fault and paid_calls==1 and not cell.flow and not cell.pending)
        assert(cell.parts.receive==paid and campaign.entities[paid.role]==paid.entity and paid.paid==1)
        assert(not pcall(campaign.build_solid_route,next_args) and paid_calls==1)
    ''')


def test_drift_after_flow_does_not_credit_more():
    runtime().execute('''
        local cell=build_all();pulse()
        local received,sent=cell.flow.received,cell.flow.sent
        local paid=cell.parts.receive
        table.insert(target.recipe.ingredients,{type="item",name="iron-gear-wheel",amount=3})
        source.output.values[cell.item]=source.output.values[cell.item]-1
        target.input.values[cell.item]=target.input.values[cell.item]+1
        game.tick=game.tick+60;local observation=campaign.observe().solid_routes.routes[cell.route]
        assert(cell.fault and observation.state=="fault" and next(observation.flow)==nil)
        assert(cell.flow.received==received and cell.flow.sent==sent and paid_calls==4)
        assert(cell.parts.receive==paid and campaign.entities[paid.role]==paid.entity)
    ''')


def test_multiple_ingredients_and_multiple_units_conserve_flow():
    runtime().execute('''
        target.recipe.ingredients[1].amount=3
        local cell=build_all()
        source.output.values[cell.item]=source.output.values[cell.item]-3
        target.crafting=true
        game.tick=game.tick+60;campaign.observe()
        assert(not cell.fault and cell.flow.sent==3 and cell.flow.received==3)
        target.crafting=false;target.products_finished=1
        game.tick=game.tick+60;campaign.observe()
        assert(not cell.fault and cell.flow.sent==3 and cell.flow.received==3)
    ''')
