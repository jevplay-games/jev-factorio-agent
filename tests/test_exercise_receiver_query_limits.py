"""Execute the generated receiver sidecar offline against Lua API-shaped doubles."""
import json
from types import SimpleNamespace

import pytest

from jev_factorio.backends.native_input_capacity import MARKER, decode, observation_command


def run_query(role_count, item_count, fail_at=0):
    lua = pytest.importorskip('lupa.lua52').LuaRuntime(unpack_returned_tuples=True)
    lua.execute('''
game={tick=1234}; calls=0; reads=0; printed={}
actor={valid=true,unit_number=17,surface={index=1},force={index=2}}
contents={}; entities={}
player={character=actor,get_main_inventory=function()
    return {get_contents=function() return contents end}
end}
jev_fle_runtime={jev_session_id="fixture",fair={actor=function() return player end},
    campaign={entities=entities,observation_snapshot_v2=function(epoch,drill,position)
        assert(epoch==4 and drill==nil and position==nil)
        calls=calls+1; table.insert(printed,"JEV_SNAPSHOT|{}")
    end}}
defines={inventory={fuel=1,furnace_source=2,assembling_machine_input=3}}
rcon={print=function(value) table.insert(printed,value) end}
function populate(role_count,item_count,fail_at)
    for i=1,item_count do
        table.insert(contents,{name=string.format("item-%03d",i),count=i})
    end
    for i=1,role_count do
        local unit=1000+i
        entities[string.format("recipe:role-%03d",i)]={valid=true,
            name="stone-furnace",type="furnace",unit_number=unit,
            surface={index=1},force={index=2},burner={},
            get_inventory=function(selector)
                assert(selector==defines.inventory.furnace_source)
                return {valid=true,get_insertable_count=function(name)
                    assert(calls==1)
                    reads=reads+1
                    if reads==fail_at then error("injected getter failure") end
                    return unit
                end}
            end}
    end
end
''')
    lua.globals().populate(role_count, item_count, fail_at)

    def to_python(value):
        if hasattr(value, 'items'):
            return {key: to_python(item) for key, item in value.items()}
        return value

    def table_to_json(value):
        return json.dumps(to_python(value), separators=(',', ':'))

    lua.globals().helpers = lua.table_from({
        'json_to_table': lambda value: lua.table_from(json.loads(value)),
        'table_to_json': table_to_json,
    })
    catalog = SimpleNamespace(machines={'stone-furnace': {'burner': True}})
    native = SimpleNamespace(_discovery_epoch=4, backend=SimpleNamespace(_drill=None),
                             catalog=catalog)
    lua.execute(observation_command(native))
    printed = list(lua.globals().printed.values())
    assert len(printed) == 2 and printed[0] == 'JEV_SNAPSHOT|{}'
    assert printed[1].startswith(MARKER)
    payload = json.loads(printed[1][len(MARKER):])
    inventory = {f'item-{i:03d}': i for i in range(1, item_count + 1)}
    entities = {f'recipe:role-{i:03d}': {'name': 'stone-furnace',
                                          'unit_number': 1000 + i}
                for i in range(1, role_count + 1)}
    sources = {role: {'state': 'owned', 'source_unit': entity['unit_number']}
               for role, entity in entities.items()}
    snapshot = {'session_id': 'fixture', 'tick': 1234, 'actor_unit': 17,
                'surface_index': 1, 'force_index': 2, 'inventory': inventory,
                'factory': {'entities': entities, 'production_sites': {
                    'protocol': 1, 'session_id': 'fixture', 'tick': 1234,
                    'sources': sources}}}
    assert lua.globals().calls == 1
    assert payload['eligible_count'] == role_count
    assert payload['item_count'] == item_count
    return payload, lua.globals().reads, decode('\n'.join(printed), snapshot, catalog)


def test_exact_pair_budget_reads_and_decodes_every_pair():
    payload, reads, result = run_query(64, 32)
    assert payload['complete'] is True
    assert reads == 2048
    assert result['complete'] is True
    assert len(result['receivers']) == 64
    for i in range(1, 65):
        row = result['receivers'][f'recipe:role-{i:03d}']
        assert row['items'] == {f'item-{j:03d}': 1000 + i for j in range(1, 33)}


@pytest.mark.parametrize(('roles', 'items'), [(64, 33), (65, 1), (1, 65)])
def test_over_budget_never_reads_and_decodes_unavailable(roles, items):
    payload, reads, result = run_query(roles, items)
    assert payload['complete'] is False
    assert payload['receivers'] == {}
    assert reads == 0
    assert result is None


def test_getter_failure_discards_partial_capacity():
    payload, reads, result = run_query(2, 3, fail_at=4)
    assert reads == 4
    assert payload['complete'] is False
    assert len(payload['receivers']['recipe:role-001']['items']) == 3
    assert payload['receivers']['recipe:role-002']['items'] == {}
    assert result is None
