"""Publication boundaries in shipped observers, using the synthetic Lua engine."""

import pytest

from test_atomic_observation_lua import CODE, EXPANDED_CODE, WATER_ORIGIN_CODE, runtime


@pytest.fixture(params=[CODE, EXPANDED_CODE, WATER_ORIGIN_CODE], ids=["v2", "anchor_v3", "water_origin_v4"])
def lua(request):
    engine = runtime(request.param)
    engine.execute('''
        output={}
        rcon.print=function(line) output[#output+1]=line end
        original_control=storage.fair.observe
        original_factory=storage.campaign.observe
        original_discovery=storage.fair.discover_mine_target
        original_serializer=helpers.table_to_json
    ''')
    return engine


def assert_fresh_publication(lua):
    lua.execute('''
        storage.fair.observe=original_control
        storage.campaign.observe=original_factory
        storage.fair.discover_mine_target=original_discovery
        helpers.table_to_json=original_serializer
        local old_campaign,old_control=campaign_count,control_count
        local previous=#output
        game.tick=game.tick+1
        storage.campaign.observation_snapshot_v2(0)
        assert(#output==previous+1 and output[#output]=="JEV_SNAPSHOT|{}")
        assert(campaign_count==old_campaign+1 and control_count==old_control+1)
        assert(captured.tick==game.tick and captured.controls.tick==game.tick)
        assert(captured.factory.tick==game.tick)
        assert(captured.factory.receipts.fresh.sequence==campaign_count)
        assert(lease==game.tick+180)
    ''')


@pytest.mark.parametrize('fault', [
    '''storage.fair.observe=function()
        local result=original_control();result.tick=result.tick-1;return result
    end''',
    '''storage.campaign.observe=function()
        local result=original_factory();result.tick=result.tick-1;return result
    end''',
    '''storage.fair.discover_mine_target=function(...)
        local result=original_discovery(...);game.tick=game.tick+1;return result
    end''',
], ids=['control_tick', 'factory_tick', 'game_tick_during_discovery'])
def test_tick_mismatch_never_publishes_and_recovers(lua, fault):
    lua.execute(fault)
    lua.execute('''
        local ok,err=pcall(storage.campaign.observation_snapshot_v2,0)
        assert(not ok and string.find(err,"Native snapshot tick changed",1,true))
        assert(#output==0 and captured==nil)
        assert(campaign_count==1 and control_count==1 and discovery_count>0)
    ''')
    assert_fresh_publication(lua)


@pytest.mark.parametrize('size,accepted', [(8 * 1024 * 1024, True), (8 * 1024 * 1024 + 1, False)],
                         ids=['exact_limit', 'one_byte_over'])
def test_serialized_payload_budget_and_recovery(lua, size, accepted):
    lua.globals().payload_size = size
    lua.globals().accepted = accepted
    lua.execute('''
        local serializer_calls=0
        helpers.table_to_json=function(value)
            serializer_calls=serializer_calls+1
            return string.rep("x",payload_size)
        end
        local ok,err=pcall(storage.campaign.observation_snapshot_v2,0)
        assert(serializer_calls==1 and ok==accepted)
        if accepted then
            assert(#output==1 and #output[1]==#"JEV_SNAPSHOT|"+payload_size)
            assert(output[1]=="JEV_SNAPSHOT|"..string.rep("x",payload_size))
        else
            assert(string.find(err,"Native observation payload budget exceeded",1,true))
            assert(#output==0)
        end
        assert(campaign_count==1 and control_count==1)
    ''')
    assert_fresh_publication(lua)
