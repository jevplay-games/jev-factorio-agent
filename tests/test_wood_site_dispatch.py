from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from jev_factorio.backends.native_factory import NativeFactory
from jev_factorio.factory_contract import allowed, validate_command
from jev_factorio.planning.factory import FactoryPlanner
from test_factory import catalog, snapshot

SITE = {"name": "tree-01", "surface_index": 1, "position": {"x": 512.0, "y": 0.0}}
RESOURCES = ("coal", "iron-ore", "copper-ore", "stone")


def resource_site(resource):
    return {**deepcopy(SITE), "name": SITE["name"] if resource == "wood" else resource}


def planned(resource="wood"):
    state = snapshot(inventory={resource: 12}, nearby_resources={resource: 512})
    state.factory["fair_resource_targets"] = {resource: resource_site(resource)}
    return state, FactoryPlanner(catalog(), state, "iron_smelting")._need(resource, 20)


def test_plan_binds_site_and_checks_fresh_evidence_and_headroom():
    state, plan = planned()
    step = plan.steps[0]
    assert step.parameters == {"resource": "wood", "quantity": 1, "site": SITE}
    assert step.allowed(state)
    for site in ({**SITE, "name": "tree-02"}, {**SITE, "surface_index": 2},
                 {**SITE, "position": {"x": 640, "y": 8}}, None):
        state.factory["fair_resource_targets"] = {"wood": site}
        assert not step.allowed(state)
    state.factory["fair_resource_targets"] = {"wood": deepcopy(SITE)}
    state.factory["inventory_insertable"] = {"wood": 0}
    assert not step.allowed(state)
    assert not allowed("factory_gather", {"resource": "wood", "quantity": 1}, state)


@pytest.mark.parametrize("headroom", [None, {}, {"coal": 10}])
def test_missing_wood_headroom_is_allowed_and_documented(headroom):
    state, plan = planned()
    if headroom is None:
        state.factory.pop("inventory_insertable", None)
    else:
        state.factory["inventory_insertable"] = headroom
    assert plan.steps[0].allowed(state)
    architecture = (Path(__file__).resolve().parents[1] / "docs/ARCHITECTURE.md").read_text()
    wood_contract = architecture.split("### Native wood gathering", 1)[1].split("### ", 1)[0]
    assert "wood headroom is checked only when available" in " ".join(wood_contract.split())


@pytest.mark.parametrize("site", [
    {}, {**SITE, "name": " "}, {**SITE, "name": "x" * 129},
    {**SITE, "surface_index": True}, {**SITE, "surface_index": 0},
    {**SITE, "position": {"x": float("nan"), "y": 0}},
    {**SITE, "position": {"x": True, "y": 0}}, {**SITE, "extra": 1},
])
def test_invalid_site_rejected(site):
    with pytest.raises(ValueError):
        validate_command("factory_gather", {"resource": "wood", "quantity": 1, "site": site})


def test_native_dispatch_uses_bound_site_and_refuses_conflicting_cache():
    state, plan = planned()
    calls = []
    fair = SimpleNamespace(harvest_bound_wood=lambda *args: calls.append(args) or 1)
    backend = SimpleNamespace(_tools=None, _fair=fair, _resources={"wood": SimpleNamespace(x=512, y=0)})
    factory = object.__new__(NativeFactory)
    factory.backend = backend
    assert factory.execute("factory_gather", plan.steps[0].parameters) == "Harvested 1 wood"
    assert len(calls) == 1 and calls[0][:2] == ("tree-01", 1) and calls[0][3] == 1
    backend._resources["wood"] = SimpleNamespace(x=640, y=8)
    with pytest.raises((ValueError, RuntimeError)):
        factory.execute("factory_gather", plan.steps[0].parameters)
    with pytest.raises((ValueError, RuntimeError)):
        factory.execute("factory_gather", {"resource": "wood", "quantity": 1})
    assert len(calls) == 1


class DiscoveredBackend:
    def __init__(self, monkeypatch, sites, *, fail=False, resource="wood"):
        import json
        import sys
        import types
        from dataclasses import dataclass

        @dataclass
        class Position:
            x: float
            y: float

        env = types.ModuleType("fle.env")
        env.Position = Position
        env.Resource = SimpleNamespace(Water="water", CrudeOil="oil")
        monkeypatch.setitem(sys.modules, "fle", types.ModuleType("fle"))
        monkeypatch.setitem(sys.modules, "fle.env", env)
        self.sites, self.fail, self.observations = sites, fail, 0
        self.harvests = []
        self.resource = resource
        self.state, self.plan = planned(resource)
        self.state.inventory.setdefault("coal", 5)
        self.state.placed_entities = ["burner-mining-drill"]
        self.state.drill_output_connected = True
        self.state.drill_status = "working"
        self.state.iron_ore_collected = 5
        self._resources, self._drill = {}, None
        self._tools = SimpleNamespace(nearest=lambda _: Position(1, 1))
        self._fair = SimpleNamespace(call=self.discover, harvest_bound_wood=self.harvest,
                                     harvest_bound_resource=self.harvest)
        self.native = object.__new__(NativeFactory)
        self.native.backend = self
        self.native.catalog = catalog()
        self.native.command = lambda _: json.dumps({
            "tick": self.state.tick, "entities": {}, "researched": [],
            "rockets_launched": 0, "rocket_baseline": 0,
            "player_connected": True, "player_bound": True, "crafting_queue": 0,
            "receipts": {}, "produced": {}, "exploration_radius": 32,
        })

    def enable_factory(self):
        return catalog()

    def discover(self, action, resource, origin, radius):
        assert action == "discover_mine_target" and radius == 1024
        if resource != self.resource:
            return {}
        site = self.sites[min(self.observations - 1, len(self.sites) - 1)]
        return deepcopy(site) if site else {}

    def observe(self):
        self.observations += 1
        self.state.tick += 1
        return self.native.observe(deepcopy(self.state))

    def harvest(self, name, surface, position, quantity, *, receipt=None):
        self.harvests.append((name, surface, position.x, position.y, quantity))
        if self.fail:
            raise RuntimeError("Synthetic lost native reply")
        self.state.inventory[self.resource] += quantity
        return quantity

    def execute(self, action, parameters):
        return self.native.execute(action, parameters)

    def act(self, action):
        assert action == "idle"
        return "Observation wait"


def saved_controller(tmp_path, backend, plan):
    from jev_factorio.controller import HierarchicalLoop
    from jev_factorio.memory import CampaignMemory

    path = tmp_path / "checkpoint.json"
    CampaignMemory(session_id="test-factory", target="iron_smelting",
                   active_goal="iron_smelting", active_plan=plan.to_dict(),
                   completed_goals={"stockpile_fuel": 10, "bootstrap_mining": 10},
                   last_tick=10).save(path)
    return HierarchicalLoop(backend, policy="deterministic", target="iron_smelting",
                            checkpoint=str(path), resume_controller=True, tick_seconds=0)


@pytest.mark.parametrize("changed", [
    {"name": "tree-02", "surface_index": 1, "position": {"x": 640, "y": 8}},
    {**SITE, "name": "tree-02"}, {**SITE, "surface_index": 2},
    {**SITE, "position": {"x": 640, "y": 8}}, None,
])
def test_retained_checkpoint_rechecks_fresh_discovery_without_dispatch(tmp_path, monkeypatch, changed):
    backend = DiscoveredBackend(monkeypatch, [SITE, changed])
    controller = saved_controller(tmp_path, backend, backend.plan)
    record = controller.step()
    assert record["action"] == "observe"
    assert not backend.harvests
    assert controller.memory.pending is None
    assert controller.memory.failures == {backend.plan.id: 1}
    if changed:
        state, _ = planned()
        state.factory["fair_resource_targets"]["wood"] = changed
        other = FactoryPlanner(catalog(), state, "iron_smelting")._need("wood", 20)
        assert controller.memory.failures.get(other.id, 0) == 0


def test_retained_checkpoint_dispatches_same_distant_site(tmp_path, monkeypatch):
    backend = DiscoveredBackend(monkeypatch, [SITE])
    controller = saved_controller(tmp_path, backend, backend.plan)
    record = controller.step()
    assert record["verified"]
    assert backend.harvests == [("tree-01", 1, 512.0, 0.0, 1)]
    assert not controller.memory.failures


@pytest.mark.parametrize("resource", ("wood", *RESOURCES))
def test_ambiguous_native_failure_survives_reload_without_redispatch(tmp_path, monkeypatch, resource):
    site = resource_site(resource)
    backend = DiscoveredBackend(monkeypatch, [site], fail=True, resource=resource)
    controller = saved_controller(tmp_path, backend, backend.plan)
    record = controller.step()
    assert record["outcome"] == "Ambiguous dispatch; verification required"
    assert controller.memory.pending["dispatch"] == "ambiguous"
    from jev_factorio.controller import HierarchicalLoop
    resumed = HierarchicalLoop(backend, policy="deterministic", target="iron_smelting",
                               checkpoint=str(tmp_path / "checkpoint.json"),
                               resume_controller=True, tick_seconds=0)
    resumed.step()
    assert len(backend.harvests) == 1
    assert resumed.memory.pending is not None
    assert resumed.memory.active_plan["id"] == backend.plan.id


@pytest.mark.parametrize("resource", ("wood", *RESOURCES))
def test_legacy_checkpoint_refuses_new_dispatch(tmp_path, monkeypatch, resource):
    from dataclasses import replace
    site = resource_site(resource)
    backend = DiscoveredBackend(monkeypatch, [site], resource=resource)
    step = backend.plan.steps[0]
    step = replace(step, parameters={"resource": resource, "quantity": step.parameters["quantity"]})
    legacy = replace(backend.plan, steps=(step,))
    controller = saved_controller(tmp_path, backend, legacy)
    record = controller.step()
    assert record["action"] == "observe"
    assert backend.harvests == [] and controller.memory.pending is None
    assert controller.memory.failures == {legacy.id: 1}


@pytest.mark.parametrize("resource", ("wood", *RESOURCES))
@pytest.mark.parametrize("dispatch", ["prepared", "ambiguous"])
def test_legacy_checkpoint_stays_available_for_reconciliation(tmp_path, monkeypatch, resource, dispatch):
    from dataclasses import replace
    from jev_factorio.controller import HierarchicalLoop
    from jev_factorio.memory import CampaignMemory
    from jev_factorio.telemetry import make_attempt

    site = resource_site(resource)
    backend = DiscoveredBackend(monkeypatch, [site], resource=resource)
    step = backend.plan.steps[0]
    step = replace(step, parameters={"resource": resource, "quantity": step.parameters["quantity"]})
    legacy = replace(backend.plan, steps=(step,))
    pending = {"started_tick": 10, "polls": 0, "action": "factory_gather",
               "dispatch": dispatch}
    memory = CampaignMemory(session_id="test-factory", target="iron_smelting",
                            active_goal="iron_smelting", active_plan=legacy.to_dict(),
                            completed_goals={"stockpile_fuel": 10, "bootstrap_mining": 10},
                            pending=pending, reservations={legacy.id: {}}, last_tick=10)
    memory.attempt = make_attempt(memory.session_id, memory.target, memory.active_plan,
                                  0, pending, process_id="a" * 32)
    path = tmp_path / "checkpoint.json"
    memory.save(path)
    controller = HierarchicalLoop(backend, policy="deterministic", target="iron_smelting",
                                  checkpoint=str(path), resume_controller=True, tick_seconds=0)
    controller.step()
    assert not backend.harvests
    assert controller.memory.pending["dispatch"] == dispatch
    assert controller.memory.active_plan["id"] == legacy.id
    assert "site" not in controller.memory.active_plan["steps"][0]["parameters"]
    assert controller.memory.attempt == memory.attempt


@pytest.mark.parametrize("resource", RESOURCES)
@pytest.mark.parametrize("change", ["same", "moved", "missing", "name", "surface"])
def test_reloaded_resource_site_admission(tmp_path, monkeypatch, resource, change):
    site = {**SITE, "name": resource}
    fresh = {
        "same": deepcopy(site), "moved": {**site, "position": {"x": 640, "y": 8}},
        "missing": None, "name": {**site, "name": "other"}, "surface": {**site, "surface_index": 2},
    }[change]
    backend = DiscoveredBackend(monkeypatch, [site, fresh], resource=resource)
    controller = saved_controller(tmp_path, backend, backend.plan)
    record = controller.step()
    assert controller.memory.pending is None
    if change == "same":
        assert record["verified"] and not controller.memory.failures
        assert backend.harvests == [(resource, 1, 512.0, 0.0, 8)]
    else:
        assert record["action"] == "observe" and not backend.harvests
        assert controller.memory.failures == {backend.plan.id: 1}
        assert backend.state.inventory[resource] == 12


@pytest.mark.parametrize("resource", RESOURCES)
def test_resource_site_headroom_identity_and_dispatch(monkeypatch, resource):
    state, plan = planned(resource)
    site = {**SITE, "name": resource}
    step = plan.steps[0]
    assert step.parameters == {"resource": resource, "quantity": 8, "site": site}
    assert step.allowed(state)
    assert plan.id == (f'factory:factory_gather:{resource}:target:20:site:'
                       f'{{"name":"{resource}","position":{{"x":512.0,"y":0.0}},"surface_index":1}}')
    state.factory["inventory_insertable"] = {resource: 8}
    assert step.allowed(state)
    for count in (7, True, 8.0, 2**32):
        state.factory["inventory_insertable"][resource] = count
        assert not step.allowed(state)
    state.factory["inventory_insertable"][resource] = 8
    state.factory["fair_resource_targets"][resource]["position"]["x"] = 513
    assert step.parameters["site"] == site and not step.allowed(state)
    for quantity in (True, 0, 1.5, 201):
        with pytest.raises(ValueError):
            validate_command("factory_gather", {**step.parameters, "quantity": quantity})
    with pytest.raises(ValueError):
        validate_command("factory_gather", {**step.parameters, "site": {**site, "name": "other"}})
    backend = DiscoveredBackend(monkeypatch, [site], resource=resource)
    for cache in ({}, {resource: SimpleNamespace(x=513, y=0)}):
        backend._resources = cache
        with pytest.raises(ValueError):
            backend.execute("factory_gather", step.parameters)
    with pytest.raises(ValueError):
        backend.execute("factory_gather", {"resource": resource, "quantity": 8})
    assert not backend.harvests


@pytest.mark.parametrize("resource", RESOURCES)
def test_session_change_refuses_resource_before_dispatch(tmp_path, monkeypatch, resource):
    backend = DiscoveredBackend(monkeypatch, [resource_site(resource)], resource=resource)
    controller = saved_controller(tmp_path, backend, backend.plan)
    observe = backend.observe

    def changed_session():
        snapshot = observe()
        if backend.observations == 2:
            snapshot.session_id = "other-session"
        return snapshot

    monkeypatch.setattr(backend, "observe", changed_session)
    with pytest.raises(ValueError, match="Session changed"):
        controller.step()
    assert not backend.harvests and controller.memory.pending is None
    assert not controller.memory.failures
