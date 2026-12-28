"""Synthetic Lua inventory shapes through the coherent Python adapter."""
from copy import deepcopy
from importlib.resources import files

import pytest

from jev_factorio.backends.native_attachment import (
    EXPANDED_OBSERVATION_PROFILE,
    LEGACY_OBSERVATION_PROFILE,
    WATER_ORIGIN_OBSERVATION_PROFILE,
)
from test_atomic_observation import setup
from test_atomic_observation_lua import (
    CODE, EXPANDED_CODE, WATER_ORIGIN_CODE, converted, runtime,
)


OBSERVERS = [
    pytest.param(CODE, LEGACY_OBSERVATION_PROFILE, id='v2'),
    pytest.param(EXPANDED_CODE, EXPANDED_OBSERVATION_PROFILE, id='v3'),
    pytest.param(WATER_ORIGIN_CODE, WATER_ORIGIN_OBSERVATION_PROFILE, id='v4'),
]
SHAPES = [
    pytest.param('{coal=8, ["iron-ore"]=3}', id='legacy-map'),
    pytest.param('{{name="coal",count=3},{name="coal",count=5},'
                 '{name="iron-ore",count=3}}', id='duplicate-stacks'),
    pytest.param('{{name="coal",count=3,quality="normal"},'
                 '{name="coal",count=5,quality={name="normal"}},'
                 '{name="iron-ore",count=3,quality={name="normal"}}}',
                 id='normal-quality-forms'),
]
EXPECTED = {'coal': 8, 'iron-ore': 3}


def synthetic_observer(code, items, craft):
    lua = runtime(code)
    lua.execute('''inventory_reads=0; capacity_reads=0
        player.get_main_inventory=function() return {valid=true,
            get_contents=function() inventory_reads=inventory_reads+1; return actor_items end,
            get_insertable_count=function(item)
                capacity_reads=capacity_reads+1
                assert(item.name=="coal" and item.quality=="normal")
                return 41
            end} end
    ''')
    lua.execute('actor_items=' + items)
    if craft:
        lua.execute('''player.index=1
            defines.events={on_pre_player_crafted_item=1,
                on_player_cancelled_crafting=2,on_player_crafted_item=3}
            local handlers={}
            script={get_event_handler=function(id) return handlers[id] end,
                on_event=function(id,handler) handlers[id]=handler end}''')
        lua.execute(files('jev_factorio').joinpath('lua/craft_jobs.lua').read_text())
    return lua


def capture(lua, payload):
    lua.execute('storage.campaign.observation_snapshot_v2(0)')
    actual = converted(lua.globals().captured)
    for parent, key in [(actual, 'anchors'), (actual['factory'], 'entities'),
                        (actual['factory'], 'researched')]:
        if parent[key] == {}:
            parent[key] = []
    payload.clear()
    payload.update(actual)
    return actual


def adapter(monkeypatch, profile, craft):
    backend, native, payload, calls = setup(monkeypatch, craft=craft)
    backend._native_attachment = {'native_installation': {'profile': profile}}
    return backend, native, payload, calls


@pytest.mark.parametrize('code,profile', OBSERVERS)
@pytest.mark.parametrize('items', SHAPES)
@pytest.mark.parametrize('craft', [False, True])
def test_inventory_shapes_cross_lua_and_decoder(monkeypatch, code, profile, items, craft):
    backend, _, payload, calls = adapter(monkeypatch, profile, craft)
    lua = synthetic_observer(code, items, craft)
    actual = capture(lua, payload)
    assert actual['inventory'] == EXPECTED
    if craft:
        assert actual['factory']['craft_job_inventory']['items'] == EXPECTED
    state = backend.observe()
    assert state.inventory == EXPECTED
    assert state.factory['inventory_insertable'] == {'coal': 41}
    assert lua.globals().inventory_reads == (2 if craft else 1)
    assert lua.globals().capacity_reads == 1
    assert len(calls) == 1 and 'observation_snapshot_v2' in calls[0]
    assert not backend.last_observation_profile['subcalls']


@pytest.mark.parametrize('code,profile', OBSERVERS)
@pytest.mark.parametrize('craft', [False, True])
def test_invalid_duplicate_quality_produces_no_observation(monkeypatch, code, profile, craft):
    backend, _, payload, calls = adapter(monkeypatch, profile, craft)
    lua = synthetic_observer(code, SHAPES[2].values[0], craft)
    capture(lua, payload)
    accepted = backend.observe()
    lua.execute('''captured=nil; game.tick=11
        actor_items={{name="coal",count=3,quality="normal"},
                     {name="coal",count=5,quality={name="uncommon"}}}
        assert(not pcall(storage.campaign.observation_snapshot_v2,0))
        assert(captured==nil)''')
    assert accepted.tick == 10 and accepted.inventory == EXPECTED
    assert len(calls) == 1
    assert lua.globals().inventory_reads == (3 if craft else 2)


@pytest.mark.parametrize('code,profile', OBSERVERS)
def test_conflicting_craft_total_cannot_replace_accepted_snapshot(monkeypatch, code, profile):
    backend, _, payload, calls = adapter(monkeypatch, profile, True)
    lua = synthetic_observer(code, SHAPES[1].values[0], True)
    capture(lua, payload)
    accepted = backend.observe()
    before = deepcopy(accepted.inventory)
    lua.execute('''game.tick=11
        player.get_main_inventory=function() return {valid=true,
            get_contents=function()
                inventory_reads=inventory_reads+1
                if inventory_reads==3 then return {{name="coal",count=9},
                    {name="iron-ore",count=3}} end
                return actor_items
            end,
            get_insertable_count=function() capacity_reads=capacity_reads+1; return 41 end} end''')
    capture(lua, payload)
    with pytest.raises(ValueError, match='inventory'):
        backend.observe()
    assert accepted.tick == 10 and accepted.inventory == before == EXPECTED
    assert len(calls) == 2 and lua.globals().inventory_reads == 4
    assert not backend.last_observation_profile['subcalls']


@pytest.mark.parametrize('items', [
    '{{name="coal",count=1,quality="uncommon"}}',
    '{{name="coal",count=-1}}',
    '{[""]=1}',
])
def test_craft_inventory_rejects_invalid_first_read(items):
    lua = synthetic_observer(CODE, SHAPES[1].values[0], True)
    lua.execute('''player.get_main_inventory=function() return {valid=true,
        get_contents=function() return ''' + items + ''' end} end
        assert(not pcall(storage.campaign.observe))''')
