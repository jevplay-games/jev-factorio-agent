"""Budget and alias coverage against the bundled Lua, using synthetic objects."""

import pytest

from test_atomic_observation import setup
from test_atomic_observation_lua import CODE, EXPANDED_CODE, WATER_ORIGIN_CODE, converted, runtime


SCENARIO = '''
lookups, getters, values = {}, {}, {}
local native = {}
for unit=1,17 do
    values[unit] = unit == 3 and 0 or unit + 20
    local id = unit
    native[id] = {valid=true, name="burner-inserter", unit_number=id,
        surface=surface, force=force,
        get_fuel_inventory=function()
            lookups[id]=(lookups[id] or 0)+1
            if id == 2 then return {valid=true} end -- unavailable getter
            return {valid=true, get_insertable_count=function(item)
                assert(item.name=="coal" and item.quality=="normal")
                getters[id]=(getters[id] or 0)+1
                return values[id]
            end}
        end}
end
local roles = {}
for unit=1,16 do roles[#roles+1]={string.format("a%02d",unit),unit} end
roles[#roles+1]={"a01_alias",1} -- before the budget is exhausted
roles[#roles+1]={"z_alias_01",1} -- after the budget is exhausted
roles[#roles+1]={"z_alias_02",2} -- previously sampled but unavailable
roles[#roles+1]={"z_alias_03",3} -- known zero
roles[#roles+1]={"z_unit_17",17} -- never sampled
local original=storage.campaign.observe
function install_roles(reverse)
    storage.campaign.entities={}
    local rows={}
    for n=1,#roles do
        local entry=roles[reverse and (#roles-n+1) or n]
        local role,unit=entry[1],entry[2]
        rows[role]={name="burner-inserter",unit_number=unit,
            position={x=unit,y=0},fuel_insertable={coal=999}}
        storage.campaign.entities[role]=native[unit]
    end
    rows.other={name="stone-furnace",unit_number=99,
        position={x=0,y=0},fuel_insertable={coal=999}}
    storage.campaign.observe=function()
        local result=original()
        result.entities=rows
        result.inventory_insertable={coal=999}
        result.inventory_insertable_evidence={tick=0}
        return result
    end
end
'''


def capture_pair(code):
    lua = runtime(code)
    lua.execute(SCENARIO)
    lua.execute('install_roles(false);storage.campaign.observation_snapshot_v2(0)')
    first = converted(lua.globals().captured)
    first_lookups = converted(lua.globals().lookups)
    first_getters = converted(lua.globals().getters)
    lua.execute('''game.tick=11;values[1]=7;values[3]=4
        lookups={};getters={};install_roles(true)
        storage.campaign.observation_snapshot_v2(0)''')
    return (first, converted(lua.globals().captured), first_lookups, first_getters,
            converted(lua.globals().lookups), converted(lua.globals().getters))


@pytest.mark.parametrize('code', [CODE, EXPANDED_CODE, WATER_ORIGIN_CODE],
                         ids=['v2', 'anchor-v3', 'water-origin-v4'])
def test_aliases_share_the_bounded_fresh_native_reads(code):
    first, second, lookups1, getters1, lookups2, getters2 = capture_pair(code)
    # Contiguous Lua numeric keys become lists through the transport helper.
    assert lookups1 == lookups2 == [1] * 16
    assert getters1 == getters2 == {unit: 1 for unit in range(1, 17) if unit != 2}
    for capture, one, three in [(first, 21, 0), (second, 7, 4)]:
        factory = capture['factory']
        rows = factory['entities']
        assert 'inventory_insertable' not in factory
        assert 'inventory_insertable_evidence' not in factory
        for role in ('a01', 'a01_alias', 'z_alias_01'):
            assert rows[role]['fuel_insertable'] == {'coal': one}
        for role in ('a03', 'z_alias_03'):
            assert rows[role]['fuel_insertable'] == {'coal': three}
        for role in ('a02', 'z_alias_02', 'z_unit_17', 'other'):
            assert 'fuel_insertable' not in rows[role]
        for unit in range(4, 17):
            assert rows[f'a{unit:02}']['fuel_insertable'] == {'coal': unit + 20}
    assert first['tick'] == 10 and second['tick'] == 11


def test_capture_preserves_zero_and_unknown_through_python_adapter(monkeypatch):
    first, _, _, _, _, _ = capture_pair(EXPANDED_CODE)
    backend, _, payload, calls = setup(monkeypatch)
    payload.clear()
    payload.update(first)
    state = backend.observe()
    rows = state.factory['entities']
    assert rows['a03']['fuel_insertable'] == {'coal': 0}
    assert rows['z_alias_03']['fuel_insertable'] == {'coal': 0}
    for role in ('a02', 'z_alias_02', 'z_unit_17', 'other'):
        assert 'fuel_insertable' not in rows[role]
    assert rows['z_alias_01']['fuel_insertable'] == {'coal': 21}
    assert len(calls) == 1
