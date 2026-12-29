"""Tick-guard coverage using synthetic Lua objects, not a Factorio runtime."""

import pytest

from test_atomic_observation_lua import (
    CODE,
    EXPANDED_CODE,
    WATER_ORIGIN_CODE,
    converted,
    runtime,
)


@pytest.mark.parametrize('code', [CODE, EXPANDED_CODE, WATER_ORIGIN_CODE],
                         ids=['v2', 'expanded-oil', 'water-origin'])
@pytest.mark.parametrize('drift', ['control', 'campaign', 'discovery'])
def test_tick_drift_rejects_snapshot_and_later_coherent_read_is_fresh(code, drift):
    lua = runtime(code)
    lua.execute('''
        -- Emit real observer profiling diagnostics, separate from snapshots.
        helpers.create_profiler=function() return {stop=function() end} end
        original_control=storage.fair.observe
        original_campaign=storage.campaign.observe
        original_tiles=surface.find_tiles_filtered
        function clear_output() captured=nil;output={} end
        function invoke() return pcall(storage.campaign.observation_snapshot_v2, 0) end
    ''')
    g = lua.globals()

    def invoke():
        g.clear_output()
        before = (g.control_count, g.campaign_count)
        result = g.invoke()
        assert (g.control_count, g.campaign_count) == (before[0] + 1, before[1] + 1)
        return result

    def messages():
        return converted(g.output)

    assert invoke() is True
    first = converted(g.captured)
    assert first['tick'] == 10
    assert first['inventory']['coal'] == 8
    assert first['factory']['receipts']['fresh']['sequence'] == 1
    assert any(isinstance(line, str) and line.startswith('JEV_SNAPSHOT|')
               for line in messages())

    if drift == 'control':
        lua.execute('''storage.fair.observe=function()
            local value=original_control();value.tick=value.tick-1;return value
        end''')
    elif drift == 'campaign':
        lua.execute('''storage.campaign.observe=function()
            local value=original_campaign();value.tick=value.tick-1;return value
        end''')
    else:
        lua.execute('''surface.find_tiles_filtered=function(q)
            -- This discovery step is reached after both fresh observations.
            assert(control_count==2 and campaign_count==2)
            game.tick=game.tick+1
            return original_tiles(q)
        end''')

    ok, error = invoke()
    assert not ok and 'Native snapshot tick changed' in error
    assert g.captured is None
    lines = messages()
    assert any(isinstance(line, list) and line[1].startswith('JEV_NATIVE_PROFILE|')
               for line in lines)
    assert not any(isinstance(line, str) and line.startswith('JEV_SNAPSHOT|')
                   for line in lines)

    lua.execute('''
        storage.fair.observe=original_control
        storage.campaign.observe=original_campaign
        surface.find_tiles_filtered=original_tiles
        game.tick=game.tick+1
        actor_items[1].count=4
        player.position.x=7
    ''')
    expected_tick = g.game.tick
    assert invoke() is True
    fresh = converted(g.captured)
    assert fresh['tick'] == expected_tick
    assert fresh['controls']['tick'] == expected_tick
    assert fresh['controls']['position']['x'] == 7
    assert fresh['inventory']['coal'] == 4
    assert fresh['factory']['tick'] == expected_tick
    assert fresh['factory']['receipts']['fresh']['sequence'] == 3
    assert g.lease == expected_tick + 180
    assert sum(isinstance(line, str) and line.startswith('JEV_SNAPSHOT|')
               for line in messages()) == 1
