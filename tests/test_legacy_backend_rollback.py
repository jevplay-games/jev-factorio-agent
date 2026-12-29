"""Legacy FLE reads retain the last accepted resource and drill references."""
from types import SimpleNamespace as NS

import pytest

from jev_factorio.backends.craft_jobs import CraftJobFactory
from test_observation_inventory_reuse import backend_fixture


def drill(name="burner-mining-drill", x=2):
    return NS(name=name, drop_position=NS(x=x, y=0), fuel={"coal": 3},
              status=NS(value="working"))


@pytest.mark.parametrize("profiled", [False, True])
@pytest.mark.parametrize("failure", ["entities", "chest", "craft_inventory", "completion"])
def test_failed_legacy_observation_restores_last_accepted_references(
        monkeypatch, profiled, failure):
    craft = failure in {"craft_inventory", "completion"}
    backend, calls = backend_fixture(
        monkeypatch, craft=craft, consolidated=False, chest=True)
    backend.profile_observations = profiled
    backend.observe()
    prior_resources = backend._resources
    prior_drill = backend._drill
    prior_items = dict(vars(prior_drill))
    prior_resource_items = dict(prior_resources)

    tools = backend._instance.namespace
    current_drill = drill(x=7)
    output = NS(name="wooden-chest", position=NS(x=7, y=0))
    tools.get_entities = lambda *args: [current_drill, output]
    original_inspect = tools.inspect_inventory
    original_native_observe = backend._factory.native.observe if craft else None

    if failure == "entities":
        def fail_entities(*args):
            calls.append("entities")
            raise RuntimeError("entity enumeration failed")
        tools.get_entities = fail_entities
        expected = RuntimeError
    elif failure == "chest":
        def fail_chest(*args):
            calls.append("chest_inventory" if args else "actor_inventory")
            if args:
                raise LookupError("chest inspection failed")
            return original_inspect(*args)
        tools.inspect_inventory = fail_chest
        expected = LookupError
    elif failure == "craft_inventory":
        def invalid_inventory(snapshot):
            snapshot.factory = {"craft_job_inventory": {"tick": snapshot.tick - 1,
                                                          "items": {"coal": 8}}}
            return snapshot
        backend._factory.native.observe = invalid_inventory
        expected = ValueError
    else:
        backend._factory.observe = lambda snapshot: snapshot
        expected = ValueError

    calls.clear()
    with pytest.raises(expected):
        backend.observe()
    assert backend._resources is prior_resources
    assert backend._resources == prior_resource_items
    assert backend._drill is prior_drill
    assert vars(backend._drill) == prior_items
    assert calls  # The failed read's attempted operations remain visible.
    if profiled:
        assert backend.last_observation_profile

    tools.get_entities = lambda *args: [current_drill, output]
    tools.inspect_inventory = original_inspect
    if failure == "craft_inventory":
        backend._factory.native.observe = original_native_observe
    elif failure == "completion":
        backend._factory.observe = CraftJobFactory.observe.__get__(
            backend._factory, CraftJobFactory)
    calls.clear()
    accepted = backend.observe()
    assert accepted.drill_status == "working"
    assert backend._resources is not prior_resources
    assert backend._drill is current_drill
    assert backend._drill is not prior_drill
    assert backend._resources
    assert calls.count("actor_inventory") == (0 if craft else 1)
    assert calls.count("chest_inventory") == 1


@pytest.mark.parametrize("profiled", [False, True])
def test_optional_resource_miss_keeps_legacy_inventory_calls(monkeypatch, profiled):
    backend, calls = backend_fixture(monkeypatch, craft=False, consolidated=False, chest=True)
    backend.profile_observations = profiled
    original = backend.native_mine_target

    def miss_coal(name):
        if name == "coal":
            raise RuntimeError("no visible coal")
        return original(name)

    backend.native_mine_target = miss_coal
    state = backend.observe()
    assert "coal" not in state.nearby_resources
    assert any("coal: no visible coal" in alert for alert in state.alerts)
    assert calls.count("actor_inventory") == 1
    assert calls.count("chest_inventory") == 1
    assert calls.count("entities") == 1
