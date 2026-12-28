"""Exercise positive discovery cache boundaries using the packaged Lua observers."""

import pytest

from test_atomic_observation_lua import CODE, EXPANDED_CODE, WATER_ORIGIN_CODE, runtime


@pytest.fixture(params=[CODE, EXPANDED_CODE, WATER_ORIGIN_CODE], ids=[
    "base", "expanded-anchor", "water-origin",
])
def observer(request):
    lua = runtime(request.param)
    lua.execute('''
        -- Count calls to the fixture implementation itself, by requested resource.
        calls = {}
        local discover = storage.fair.discover_mine_target
        storage.fair.discover_mine_target = function(item, origin, radius)
            calls[#calls + 1] = {item=item, radius=radius}
            return discover(item, origin, radius)
        end
        function assert_searches(start, expected_radius)
            local expected = {"wood", "coal", "iron-ore", "copper-ore", "stone"}
            for i, item in ipairs(expected) do
                assert(calls[start + i - 1].item == item)
                assert(calls[start + i - 1].radius == expected_radius)
            end
        end
        function snapshot() storage.campaign.observation_snapshot_v2(0) end
    ''')
    return lua


def test_hit_at_lifetime_boundary_does_not_refresh_expiry(observer):
    observer.execute('''
        snapshot()
        assert(discovery_count == 5 and #calls == 5)
        assert_searches(1, 256)
        game.tick = 1810 -- Exactly 1800 ticks after the original search.
        snapshot()
        assert(discovery_count == 5 and #calls == 5)
        assert(captured.cache.hits == 5 and captured.cache.misses == 0)
        game.tick = 1811
        snapshot()
        assert(discovery_count == 10 and #calls == 10)
        assert_searches(6, 256)
        assert(captured.cache.hits == 0 and captured.cache.misses == 5)
    ''')


def test_negative_cell_uses_floor_at_sixteen_tile_edge(observer):
    observer.execute('''
        player.position = {x=-0.25, y=-0.25}
        snapshot()
        assert(discovery_count == 5 and #calls == 5)
        player.position = {x=-16, y=-15.75}
        snapshot()
        assert(discovery_count == 5 and #calls == 5)
        assert(captured.cache.hits == 5 and captured.cache.misses == 0)
        player.position.x = -16.25
        snapshot()
        assert(discovery_count == 10 and #calls == 10)
        assert_searches(6, 256)
        assert(captured.cache.hits == 0 and captured.cache.misses == 5)
    ''')


def test_radius_change_alone_invalidates_all_five_searches(observer):
    observer.execute('''
        local observe = storage.campaign.observe
        local radius = 8
        storage.campaign.observe = function()
            local result = observe()
            result.exploration_radius = radius
            return result
        end
        snapshot()
        assert(discovery_count == 5 and #calls == 5)
        assert_searches(1, 256)
        radius = 9
        snapshot()
        assert(discovery_count == 10 and #calls == 10)
        assert_searches(6, 288)
        assert(captured.cache.hits == 0 and captured.cache.misses == 5)
    ''')


def test_only_depleted_entry_retried_and_other_state_remains_fresh(observer):
    observer.execute('''
        snapshot()
        assert(discovery_count == 5 and #calls == 5)
        assert_searches(1, 256)
        assert(captured.inventory.coal == 8 and captured.controls.tick == 10)
        assert(captured.factory.receipts.fresh.sequence == 1)
        resources.coal.amount = 0
        actor_items[1].count = 4
        game.tick = 11
        snapshot()
        assert(discovery_count == 6 and #calls == 6)
        assert(calls[6].item == "coal" and calls[6].radius == 256)
        assert(captured.cache.hits == 4 and captured.cache.misses == 1)
        assert(captured.targets.coal == nil)
        for _, item in ipairs({"wood", "iron-ore", "copper-ore", "stone"}) do
            assert(captured.targets[item].unit_number == resources[item].unit_number)
        end
        assert(captured.inventory.coal == 4 and captured.tick == 11)
        assert(captured.controls.tick == 11 and control_count == 2 and lease == 191)
        assert(captured.factory.receipts.fresh.sequence == 2 and campaign_count == 2)
    ''')
