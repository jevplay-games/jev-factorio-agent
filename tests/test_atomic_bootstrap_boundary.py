"""Synthetic Lua-to-Python coverage, not a native Factorio qualification."""
import copy
import json
import re

import pytest
from lupa.lua52 import LuaError

from test_atomic_observation import setup
from test_atomic_observation_lua import EXPANDED_CODE, converted, runtime


def test_inclusive_bootstrap_limit_through_lua_and_adapter(monkeypatch):
    lua = runtime(EXPANDED_CODE)
    lua.execute('''
        for i=1,63 do
            add_drill(100+i,100+4*i,100)
            add_chest(300+i,-100-4*i,100)
        end
        add_drill(51,10,0)
        add_chest(52,12,0)
        assert(#entities==128 and entities[127].unit_number==51)
    ''')
    backend, native, _, calls = setup(monkeypatch)

    def command(script):
        calls.append(script)
        match = re.search(r'observation_snapshot_v2\(([^)]*)\)', script)
        assert match and script.count('observation_snapshot_v2(') == 1
        lua.execute('storage.campaign.observation_snapshot_v2(' + match.group(1) + ')')
        actual = converted(lua.globals().captured)
        for parent, key in [(actual, 'anchors'), (actual['factory'], 'entities'),
                            (actual['factory'], 'researched')]:
            if parent[key] == {}:
                parent[key] = []
        return 'JEV_SNAPSHOT|' + json.dumps(actual)

    backend._instance.rcon_client.send_command = command

    def check_success(state, query_start):
        actual = converted(lua.globals().captured)
        bootstrap = actual['bootstrap']
        assert len(bootstrap['placed_entities']) == 128
        assert bootstrap['placed_entities'].count('burner-mining-drill') == 64
        assert bootstrap['placed_entities'].count('wooden-chest') == 64
        assert bootstrap['drill']['unit_number'] == 51
        assert bootstrap['drill']['fuel'] == {'coal': 3}
        assert bootstrap['output_connected'] and bootstrap['iron_ore_collected'] == 7
        assert state.inventory == {'coal': 8}
        assert state.drill_fuel == 3 and state.drill_status == 'working'
        assert state.iron_ore_collected == 7 and state.drill_output_connected
        assert backend._drill.unit_number == 51
        query = lua.globals().queries[query_start]
        assert query['radius'] == 1000 and query['limit'] == 129
        assert lua.eval('function(q) return q.force == force end')(query)
        assert set(converted(query['name'])) == {'burner-mining-drill', 'wooden-chest'}
        endpoint = lua.globals().queries[query_start + 1]
        assert endpoint['radius'] == .75 and endpoint['limit'] == 2
        assert actual['bounds']['bootstrap_limit'] == 129
        assert bootstrap['query_limit'] == 129

    first = backend.observe()
    check_success(first, 1)
    assert len(calls) == 1 and 'observation_snapshot_v2(0,nil,nil)' in calls[0]
    count = lua.globals().query_count
    lua.execute('''
        for i=1,64 do entities[i],entities[129-i]=entities[129-i],entities[i] end
        assert(entities[2].unit_number==51)
    ''')
    second = backend.observe()
    check_success(second, count + 1)
    assert len(calls) == 2
    assert 'observation_snapshot_v2(0,51,{x=10,y=0})' in calls[1]

    prior_bootstrap = copy.deepcopy(converted(lua.globals().captured)['bootstrap'])
    prior_drill = backend._drill
    prior_identity = native._coherent_identity
    prior_tick = native._coherent_tick
    output_count = len(lua.globals().output)
    count = lua.globals().query_count
    lua.execute('add_chest(999,0,20); assert(#entities==129)')
    with pytest.raises(LuaError, match='Bootstrap observation budget exceeded'):
        backend.observe()
    assert len(calls) == 3
    assert 'observation_snapshot_v2(0,51,{x=10,y=0})' in calls[2]
    assert lua.globals().query_count == count + 1
    query = lua.globals().queries[count + 1]
    assert query['radius'] == 1000 and query['limit'] == 129
    assert len(lua.globals().output) == output_count
    assert converted(lua.globals().captured)['bootstrap'] == prior_bootstrap
    assert backend._drill is prior_drill
    assert native._coherent_identity == prior_identity and native._coherent_tick == prior_tick
    assert second.drill_output_connected and second.iron_ore_collected == 7
