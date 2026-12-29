"""Remainder identities at the background candidate boundaries."""
from copy import deepcopy

import pytest

from jev_factorio.background import BackgroundMemory, BackgroundWorkLoop
from jev_factorio.skills import Plan, Step
from jev_factorio.telemetry import make_attempt
from test_background_work import ReceiptBackend, controller


def gather(goal, quantity=20, identity="gather-iron"):
    return Plan(identity, goal, "Gather ore", (Step(
        "factory_gather", "inventory", "iron-ore", 20,
        parameters={"resource": "iron-ore", "quantity": quantity}),))


def resumed(backend, tmp_path):
    return BackgroundWorkLoop(backend, policy="deterministic", factory_scheduling="ready-work",
                              target="automation_science", checkpoint=str(tmp_path / "state.json"),
                              resume_controller=True, tick_seconds=0)


def ambiguous(loop, plan):
    loop.memory.active_plan = plan.to_dict()
    loop.memory.step_index = 0
    loop.memory.pending = {"action": "factory_gather", "started_tick": 10,
                           "polls": 1, "dispatch": "ambiguous"}
    loop.memory.status = "uncertain"
    loop.memory.attempt = make_attempt(loop.memory.session_id, loop.target,
                                       loop.memory.active_plan, 0, loop.memory.pending,
                                       process_id=loop._process_id)
    loop._save()


def test_unpinned_pending_checkpoint_cannot_refresh_exhausted_budget(tmp_path, monkeypatch):
    backend = ReceiptBackend()
    controller(backend, tmp_path).step()
    loop = resumed(backend, tmp_path)
    loop._observe()
    job = deepcopy(loop.memory.background_job)
    original = gather(loop.target)
    calls = deepcopy(backend.calls)
    monkeypatch.setattr("jev_factorio.background.independent_candidates",
                        lambda goal, state, *args: [gather(goal, 20 - state.inventory.get("iron-ore", 0))])
    for amount in (6, 7):
        ambiguous(loop, original)
        backend.state.inventory["iron-ore"] = amount
        loop = resumed(backend, tmp_path)
        assert loop.step()["action"] == "reconcile"
        assert backend.calls == calls
        loop = resumed(backend, tmp_path)
        state = loop._observe()
        plans, _ = loop._compile_candidates(state)
        if amount == 6:
            assert plans[0].id == original.id
        else:
            assert plans[0].id.startswith("background-wait:")
        assert loop.memory.failures == {original.id: amount - 5}
        assert loop.memory.background_job == job
        assert loop.memory.pending is None


def test_public_partial_gathers_survive_reload_with_paid_craft(tmp_path, monkeypatch):
    from test_background_gather_settlement import gather as planned_gather, reconcile, setup

    backend, path, loop = setup(tmp_path, monkeypatch)
    original = planned_gather(loop, loop._observe())
    job = deepcopy(loop.memory.background_job)
    loop.memory.failures[original.id] = 1
    for amount in (6, 7):
        assert loop.step()["pending"]["dispatch"] == "ambiguous"
        calls = deepcopy(backend.calls)
        loop, state = reconcile(backend, path)
        plans, _ = loop._compile_candidates(state)
        assert plans[0].id == f"{original.id}:remainder-quantity:{20 - amount}"
        assert loop.memory.failures[original.id] == 2
        assert loop.memory.background_job == job
        assert loop.memory.pending is None
    assert [e["observed_inventory"] for e in loop.memory.history
            if e["kind"] == "gather_partial_progress"] == [6, 7]
    loop.memory.failures[original.id + ":remainder-quantity:13"] = 2
    plans, _ = loop._compile_candidates(state)
    assert plans[0].id.startswith("background-wait:")
    assert backend.calls == calls
    del backend.execute  # Restore the mock's ordinary successful dispatch.
    del loop.memory.failures[original.id + ":remainder-quantity:13"]
    record = loop.step()
    assert record["action"] == "factory_gather"
    assert backend.calls[-1] == ("factory_gather", {"resource": "iron-ore", "quantity": 13})
    assert loop.memory.failures[original.id] == 2
    assert loop.memory.background_job == job


@pytest.mark.parametrize("path", ["job", "research", "ordinary"])
@pytest.mark.parametrize("change", ["valid", "missing", "session", "site", "goal", "item", "threshold", "attempt", "stale", "unchanged", "same", "exhausted"])
def test_candidate_boundary_respects_receipts_and_waits(tmp_path, monkeypatch, path, change):
    backend = ReceiptBackend()
    if path == "job":
        controller(backend, tmp_path).step()
        loop = resumed(backend, tmp_path)
        loop._observe()
    else:
        loop = BackgroundWorkLoop(backend, policy="deterministic", factory_scheduling="ready-work",
                                  target="automation_science", tick_seconds=0)
        loop.memory = BackgroundMemory(backend.state.session_id, loop.target, active_goal=loop.target)
    state = deepcopy(backend.state)
    state.inventory["iron-ore"] = 6
    original = gather(loop.target)
    candidate = gather(loop.target, 14)
    loop.memory.failures[original.id] = 2
    loop.memory.event("gather_partial_progress", session_id=state.session_id, plan=original.to_dict(),
                      step_index=0, observed_inventory=6, tick=state.tick, started_tick=1, attempt_id="attempt")
    receipt = loop.memory.history[-1]
    if change == "missing": loop.memory.history.clear()
    elif change == "session": receipt["session_id"] = "another-session"
    elif change == "site": receipt["plan"]["id"] += ":other-site"
    elif change == "goal": receipt["plan"]["goal"] = "other-goal"
    elif change == "item": receipt["plan"]["steps"][0]["item"] = "copper-ore"
    elif change == "threshold": receipt["plan"]["steps"][0]["threshold"] = 21
    elif change == "attempt": receipt["attempt_id"] = ""
    elif change == "stale": receipt["tick"] = state.tick + 1
    elif change == "unchanged": state.inventory["iron-ore"] = 0
    elif change == "same": receipt["plan"]["steps"][0]["parameters"]["quantity"] = 14
    elif change == "exhausted": loop.memory.failures[original.id + ":remainder-quantity:14"] = 2
    wait = Plan("research-wait", loop.target, "Wait", (Step("factory_wait", "research_progress"),))
    monkeypatch.setattr("jev_factorio.background.independent_candidates", lambda *args: [candidate])
    if path != "job":
        # Keep the inherited compiler's normalization for the ordinary path.
        monkeypatch.setattr("jev_factorio.planning.ready_work.compile_ready_factory",
                            lambda *args, **kwargs: ([wait] if path == "research" else [candidate], ""))
        loop.catalog = backend.enable_factory()
    plans, _ = loop._compile_candidates(state)
    if change == "valid" and path == "ordinary":
        # A legacy history row remains a base receipt, not an independent retry.
        assert plans[0].id == original.id + ":remainder-quantity:14"
    elif path == "job":
        assert plans[0].id.startswith("background-wait:")
    elif path == "research":
        assert plans[0].id == "research-wait"
    else:
        assert plans[0].id == (original.id + ":remainder-quantity:14" if change == "exhausted" else original.id)
