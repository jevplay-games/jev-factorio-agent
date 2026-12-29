"""Legacy helper discoveries are published only when their coordinates are usable."""

from types import SimpleNamespace

import pytest

from test_campaign_observation import observation_fixture


def position(x=3, y=4):
    return SimpleNamespace(x=x, y=y)


@pytest.mark.parametrize("bad", [
    None,
    SimpleNamespace(x=1),
    SimpleNamespace(y=1),
    position(True, 2),
    position(1, float("inf")),
    position(float("nan"), 2),
    position(10**400, 2),
])
@pytest.mark.parametrize("bad_resource", ["water", "crude-oil"])
def test_invalid_optional_location_clears_only_its_resource_and_recovers(monkeypatch, bad, bad_resource):
    factory, state, payload = observation_fixture(monkeypatch)
    state.nearby_resources.update({"water": 91.0, "crude-oil": 92.0})
    factory.backend._resources.update({"water": position(9, 9), "crude-oil": position(8, 8)})
    calls = []

    def nearest(resource):
        calls.append(resource)
        if resource == bad_resource:
            return bad
        return position(6, 8)

    factory.backend._tools.nearest = nearest
    result = factory.observe(state)

    assert bad_resource not in factory.backend._resources
    assert bad_resource not in result.nearby_resources
    sibling = "crude-oil" if bad_resource == "water" else "water"
    assert factory.backend._resources[sibling] == position(6, 8)
    assert result.nearby_resources[sibling] == 10.0
    assert calls == ["water", "crude-oil"]
    assert factory.backend._observation_profile.cache == {"hits": 0, "misses": 5}

    def recovered(resource):
        calls.append(resource)
        return position(3, 4)

    factory.backend._tools.nearest = recovered
    payload["factory"]["tick"] = 11
    result = factory.observe(state)
    assert factory.backend._resources[bad_resource] == position(3, 4)
    assert result.nearby_resources[bad_resource] == 5.0
    assert calls == ["water", "crude-oil", "water", "crude-oil"]
    assert factory.backend._observation_profile.cache == {"hits": 0, "misses": 10}


@pytest.mark.parametrize("coords", [
    {"x": True, "y": 1},
    {"x": float("inf"), "y": 1},
    {"x": 10**400, "y": 1},
])
def test_invalid_mandatory_coordinates_reject_without_publication(monkeypatch, coords):
    factory, state, payload = observation_fixture(monkeypatch)
    state.nearby_resources["iron-ore"] = 7.0
    factory.backend._resources["iron-ore"] = position(7, 7)
    old_factory = state.factory
    payload["targets"] = {
        "iron-ore": {"name": "iron-ore", "surface_index": 1, "position": coords}
    }
    with pytest.raises(ValueError):
        factory.observe(state)
    assert factory.backend._resources["iron-ore"] == position(7, 7)
    assert state.nearby_resources["iron-ore"] == 7.0
    assert state.factory is old_factory
    assert factory.backend._observation_profile.cache == {}


def test_mandatory_distance_must_be_finite_before_publication(monkeypatch):
    factory, state, payload = observation_fixture(monkeypatch)
    state.player_position = (-1e308, 0.0)
    payload["targets"] = {
        "iron-ore": {"name": "iron-ore", "surface_index": 1,
                     "position": {"x": 1e308, "y": 0}}
    }
    with pytest.raises(ValueError, match="coordinates"):
        factory.observe(state)
    assert "iron-ore" not in factory.backend._resources
    assert factory.backend._observation_profile.cache == {}

