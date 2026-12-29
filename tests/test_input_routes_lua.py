"""Execute the actual Lua route adapter with a synthetic engine fixture."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / "src/jev_factorio/lua/input_routes.lua"
FIXTURE = ROOT / "tests/fixtures/input_routes_runtime.lua"


def execute(code: str, tmp_path: Path) -> None:
    script = FIXTURE.read_text() + "\n" + ADAPTER.read_text() + "\n" + code
    try:
        from lupa.lua54 import LuaRuntime
    except ImportError:
        executable = shutil.which("luatex")
        if executable is None:
            pytest.skip("Requires Lupa or LuaTeX for the synthetic Lua test")
        path = tmp_path / "scenario.lua"
        path.write_text(script)
        result = subprocess.run([executable, "--luaonly", str(path)], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        LuaRuntime().execute(script)


@pytest.mark.parametrize("code", [
    'local row=storage.campaign.observe().input_routes.sources["recipe:iron-plate"]; assert(row and #row.steps<=66); assert(placements==0); assert(row.steps[1].part=="inserter" and row.steps[#row.steps].part=="drill")',
    'local a=storage.campaign.observe().input_routes.sources["recipe:iron-plate"].layout; assert(storage.campaign.observe().input_routes.sources["recipe:iron-plate"].layout==a)',
    'local cell=build_all(); assert(placements==#cell.steps and not cell.flow); assert(stock["transport-belt"]==200-cell.belt_count)',
    'local cell=build_all();pulse();pulse();assert(not cell.flow);pulse();assert(cell.flow and cell.flow.new_plates==3 and cell.flow.mined==3)',
    'local cell=build_all();game.tick=game.tick+180;storage.campaign.observe();assert(not cell.flow)',
    'local cell=build_all();chest.get_inventory(4).values["iron-plate"]=10;game.tick=game.tick+180;storage.campaign.observe();assert(not cell.flow)',
    'local cell=build_all();cell.parts["belt:1"].entity.lines[1].values["copper-ore"]=1;storage.campaign.observe();assert(cell.fault)',
    'local cell=build_all();cell.parts["belt:1"].entity.direction=12;storage.campaign.observe();assert(cell.fault)',
    'local cell=build_all();cell.parts["belt:1"].entity.valid=false;storage.campaign.observe();assert(cell.fault)',
    'local cell=build_all();cell.parts.inserter.entity.drop_target=nil;game.tick=game.tick+121;storage.campaign.observe();assert(cell.fault)',
    'local cell=build_all();assert(not pcall(storage.campaign.transfer,"recipe:iron-plate","iron-ore",1,"x",false));assert(not pcall(storage.campaign.transfer,"out:chest","iron-plate",1,"x",true))',
    'local cell=build_all();storage.campaign.transfer(cell.parts.drill.role,"coal",5,"fuel",false);assert(stock.coal==95);assert(cell.parts.drill.entity.get_inventory(1).values.coal==5)',
    'local cell=build_all();pulse();pulse();pulse();storage.campaign.transfer("out:chest","iron-plate",3,"collect",true);assert(stock["iron-plate"]==3)',
    'local row=storage.campaign.observe().input_routes.sources["recipe:iron-plate"];stock["transport-belt"]=#row.steps-2+19;assert(not pcall(storage.campaign.prepare_input_route,{source=row.source,layout=row.layout,part="inserter",receipt="a",reserve_belts=20}));assert(placements==0)',
    'local row=storage.campaign.observe().input_routes.sources["recipe:iron-plate"];assert(not pcall(storage.campaign.prepare_input_route,{source=row.source,layout=row.layout,part="drill",receipt="a",reserve_belts=0}));assert(placements==0)',
    'local row=storage.campaign.observe().input_routes.sources["recipe:iron-plate"];player.crafting_queue_size=1;assert(not pcall(storage.campaign.prepare_input_route,{source=row.source,layout=row.layout,part="inserter",receipt="a",reserve_belts=20}));assert(placements==0)',
    'obstacle=function(q) return q.name=="transport-belt" end;assert(next(storage.campaign.observe().input_routes.sources)==nil);assert(placements==0)',
    'local cell=build_all();resources[1].amount=resources[1].amount-3;game.tick=game.tick+60;storage.campaign.observe();assert(cell.fault and not cell.flow)',
    'local cell=build_all();source.products_finished=source.products_finished-1;storage.campaign.observe();assert(cell.fault)',
    'local cell=build_all();game.tick=game.tick-1;storage.campaign.observe();assert(cell.fault)',
    'local cell=build_all();source.get_inventory(2).values["iron-ore"]=1;game.tick=game.tick+60;storage.campaign.observe();assert(cell.fault)',
    'local cell=build_all();local part=cell.parts["belt:1"];assert(not pcall(storage.campaign.transfer,part.role,"coal",1,"x",false))',
])
def test_route_runtime(code, tmp_path):
    execute(code, tmp_path)


def test_reattachment_preserves_single_observer_and_receipts(tmp_path):
    adapter = ADAPTER.read_text()
    execute('local cell=build_all(); local before=placements\n' + adapter + '\npulse();pulse();pulse();assert(cell.flow and placements==before)', tmp_path)


def test_receipt_collision_rejected_before_preparation_and_placement(tmp_path):
    execute('''
        local row=campaign.observe().input_routes.sources["recipe:iron-plate"]
        local p={source=row.source,layout=row.layout,part="inserter",receipt="used",reserve_belts=20}
        local other={parts={drill={receipt="used"}}}
        storage.input_routes.cells["recipe:copper-plate"]=other
        local before=stock["burner-inserter"]
        assert(not pcall(campaign.prepare_input_route,p))
        assert(not storage.input_routes.cells[row.source] and placements==0 and stock["burner-inserter"]==before)
        storage.input_routes.cells["recipe:copper-plate"]=nil
        campaign.prepare_input_route(p)
        storage.input_routes.cells["recipe:copper-plate"]=other
        player.position=row.steps[1].position
        assert(not pcall(campaign.build_input_route,p))
        assert(placements==0 and stock["burner-inserter"]==before)
        p.receipt="fresh"
        campaign.build_input_route(p)
        storage.input_routes.cells["recipe:copper-plate"]=nil
        local observed=campaign.observe().input_routes.sources[row.source]
        assert(observed.parts.inserter.receipt=="fresh" and placements==1)
        assert(stock["burner-inserter"]==before-1)
    ''', tmp_path)


@pytest.mark.parametrize("background", [False, True])
def test_composed_output_input_reattachment_preserves_bounded_chain(background):
    runtime = pytest.importorskip("lupa").LuaRuntime()
    runtime.execute((ROOT / "tests/fixtures/output_buffers_runtime.lua").read_text())
    runtime.execute("base_observe=campaign.observe; base_transfer=campaign.transfer")
    craft = (ROOT / "src/jev_factorio/lua/craft_jobs.lua").read_text()
    if background:
        runtime.execute("""
            defines.events.on_pre_player_crafted_item=2
            defines.events.on_player_cancelled_crafting=3
            defines.events.on_player_crafted_item=4
            player.index=1; player.character={unit_number=9}
            force.index=1; surface.index=1
            player.get_main_inventory=function()
                return {get_contents=function() return {} end}
            end
        """)
        runtime.execute(craft)
    runtime.execute("buffer_base_observe=campaign.observe")
    output = (ROOT / "src/jev_factorio/lua/output_buffers.lua").read_text()
    runtime.execute(output)
    runtime.execute("install_parts(); commission()")
    runtime.execute(ADAPTER.read_text())
    for _ in range(25):
        if background:
            runtime.execute(craft)
        runtime.execute(output)
        runtime.execute(ADAPTER.read_text())
        runtime.execute("""
            assert(storage.output_buffers.previous_observe==buffer_base_observe)
            assert(storage.output_buffers.previous_transfer==base_transfer)
            assert(storage.input_routes.previous_observe==storage.output_buffers.observer)
            assert(storage.input_routes.previous_transfer==storage.output_buffers.transfer)
            assert(campaign.observe().output_buffers.sources["recipe:iron-plate"].flow.received==3)
            assert(not pcall(campaign.transfer,cell.chest_role,"iron-plate",1,"seed",false))
            assert(build_calls==2)
        """)
        if background:
            runtime.execute("assert(campaign.craft_jobs.previous_observe==base_observe)")
    if background:
        runtime.execute("handlers[3]=function() end")
        with pytest.raises(Exception, match="Craft event handler changed"):
            runtime.execute(craft)
    runtime.execute("handlers[1]=function() end")
    with pytest.raises(Exception, match="Unexpected tick handler"):
        runtime.execute(output)


def test_new_output_requires_more_than_preloaded_furnace_material(tmp_path):
    execute('source.get_inventory(2).values["iron-ore"]=5;local cell=build_all();pulse();pulse();pulse();assert(not cell.flow);for n=1,5 do pulse() end;assert(cell.flow)', tmp_path)


def test_composed_reattachment_preserves_paid_route_and_flow():
    runtime = pytest.importorskip("lupa").LuaRuntime()
    runtime.execute(FIXTURE.read_text())
    runtime.execute("""
        source.type="furnace"
        storage.fair.tick_handler=function() end
        handlers[1]=storage.fair.tick_handler
        local output=storage.output_buffers
        output.protocol=1; output.offers={}
        output.observer=nil; output.transfer=nil
        local cell=output.cells["recipe:iron-plate"]
        cell.source="recipe:iron-plate"; cell.source_position=source.position
        cell.chest_position=chest.position; cell.inserter_position=output_arm.position
        cell.direction=output_arm.direction
        cell.parts.chest.role="out:chest"; cell.parts.chest.unit_number=chest.unit_number
        cell.parts.inserter.role="out:arm"; cell.parts.inserter.unit_number=output_arm.unit_number
        base_observe=storage.campaign.observe; base_transfer=storage.campaign.transfer
    """)
    output = (ROOT / "src/jev_factorio/lua/output_buffers.lua").read_text()
    runtime.execute(output)
    runtime.execute(ADAPTER.read_text())
    runtime.execute("route_cell=build_all(); initial_placements=placements")
    for _ in range(25):
        runtime.execute(output)
        runtime.execute(ADAPTER.read_text())
        runtime.execute("""
            assert(storage.output_buffers.previous_observe==base_observe)
            assert(storage.output_buffers.previous_transfer==base_transfer)
            pulse()
            assert(not route_cell.fault and placements==initial_placements)
        """)
    runtime.execute("assert(route_cell.flow and route_cell.flow.new_plates>=3)")


def test_productivity_drift_invalidates_existing_route(tmp_path):
    execute('local cell=build_all();source.force.mining_drill_productivity_bonus=0.1;storage.campaign.observe();assert(cell.fault)', tmp_path)


@pytest.mark.parametrize("member", ["observe", "transfer"])
def test_reattachment_rejects_replaced_observer_or_transfer(tmp_path, member):
    execute('storage.campaign.' + member + '=function() end\nlocal ok=pcall(function()\n' + ADAPTER.read_text() + '\nend);assert(not ok)', tmp_path)


def test_belt_directions_match_real_step_coordinates(tmp_path):
    execute("""
        local row=storage.campaign.observe().input_routes.sources["recipe:iron-plate"]
        assert(tonumber(row.layout:match(":belts:(%d+)$"))==#row.steps-2)
        local parts={};for _,spec in ipairs(row.steps) do parts[spec.part]=spec end
        local vectors={[0]={x=0,y=-1},[4]={x=1,y=0},[8]={x=0,y=1},[12]={x=-1,y=0}}
        for n=1,#row.steps-2 do
            local current=parts["belt:"..n]
            local following=parts["belt:"..(n+1)] or parts.inserter
            local v=vectors[current.direction]
            assert(current.position.x+v.x==following.position.x)
            assert(current.position.y+v.y==following.position.y)
        end
    """, tmp_path)


def test_empty_ore_survey_skips_layout_probes_and_can_recover_after_resurvey(tmp_path):
    execute('''
        resources={}
        local probes=0
        local original=source.surface.can_place_entity
        source.surface.can_place_entity=function(q) probes=probes+1; return original(q) end
        local result=storage.campaign.observe().input_routes
        assert(next(result.sources)==nil and placements==0 and probes==0)
        assert(result.diagnostics["recipe:iron-plate"].reason=="ore_outside_local_survey")
        resources[1]={name="iron-ore",position={x=0.5,y=0.5},amount=1000,valid=true,minable=true}
        game.tick=game.tick+300
        local row=storage.campaign.observe().input_routes.sources["recipe:iron-plate"]
        assert(row and #row.steps<=66 and probes>0 and placements==0)
    ''', tmp_path)

@pytest.mark.parametrize('change,reason', [
    ('drill.drop_position=nil', 'drill_drop_position_missing'),
    ('drill.drop_position={x=first.position.x+1,y=first.position.y}', 'drill_drop_tile_mismatch'),
    ('drill.drop_position={x=0/0,y=first.position.y}', 'drill_drop_tile_mismatch'),
    ('drill.drop_position={x=math.huge,y=first.position.y}', 'drill_drop_tile_mismatch'),
    ('drill.drop_target=source', 'drill_drop_target_mismatch'),
    ('cell.parts.inserter.entity.pickup_target=nil', 'inserter_pickup_target_mismatch'),
    ('first.belt_neighbours.outputs={}', 'belt_neighbours_mismatch:1'),
])
def test_drill_delivery_rejects_invalid_evidence(change, reason, tmp_path):
    execute('local cell=build_all();local drill=cell.parts.drill.entity;'
            'local first=cell.parts["belt:1"].entity;drill.drop_target=nil;'
            + change + ';local proof=storage.input_routes.inspect("recipe:iron-plate");'
            'assert(proof.geometry_valid and not proof.topology_valid);'
            f'assert(proof.reason=="{reason}");'
            'game.tick=game.tick+121;campaign.observe();assert(cell.fault and not cell.flow)', tmp_path)


def test_nil_drill_target_accepts_native_drop_tile_but_requires_flow(tmp_path):
    execute('''local cell=build_all();local drill=cell.parts.drill.entity
        local first=cell.parts["belt:1"].entity
        drill.drop_target=nil
        drill.drop_position={x=first.position.x,y=first.position.y+0.203125}
        game.tick=game.tick+180
        local row=campaign.observe().input_routes.sources["recipe:iron-plate"]
        assert(row.topology and not cell.fault and not cell.flow)
        pulse();pulse();assert(not cell.flow);pulse();assert(cell.flow)
    ''', tmp_path)


def test_inspection_preserves_latched_fault_and_flow_counters(tmp_path):
    execute('''local cell=build_all();cell.parts.drill.entity.drop_target=nil
        cell.fault="input_topology_changed"
        local previous=cell.previous;local mined=cell.mined;local placements_before=placements
        local proof=storage.input_routes.inspect("recipe:iron-plate")
        assert(proof.geometry_valid and proof.topology_valid and proof.reason=="valid")
        assert(proof.fault==cell.fault and proof.layout==cell.layout and proof.source_unit==cell.source_unit)
        assert(cell.fault=="input_topology_changed" and cell.previous==previous and cell.mined==mined)
        assert(not cell.flow and placements==placements_before)
        local observed=campaign.observe()
        assert(observed.input_routes.sources["recipe:iron-plate"].state=="fault")
        assert(observed.input_routes.diagnostics["recipe:iron-plate"].fault==cell.fault)
        assert(observed.input_routes.diagnostics["recipe:iron-plate"].topology_reason=="valid")
    ''', tmp_path)


def test_inspection_rejects_changed_owned_identity(tmp_path):
    execute('''local cell=build_all()
        cell.parts["belt:1"].entity.unit_number=999999
        local proof=storage.input_routes.inspect("recipe:iron-plate")
        assert(not proof.geometry_valid and not proof.topology_valid)
        assert(proof.reason=="input_identity_changed" and not cell.fault)
    ''', tmp_path)
