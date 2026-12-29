"""Offline write-ahead, reconciliation and reload controls for partial gathers."""
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta
import json

import pytest

from jev_factorio.background import BackgroundWorkLoop
from jev_factorio.planning.background_gather import settled_remainder_plan
from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.skills import Plan, Step
from jev_factorio.telemetry import fingerprint
from test_background_work import ReceiptBackend, controller


SOURCE = {"commit": "a" * 40, "source_sha256": "b" * 64}


def gather(loop, state):
    return FactoryPlanner(loop.catalog, state, loop.target)._need("iron-ore", 20)


def resume(backend, path, source=SOURCE):
    loop = BackgroundWorkLoop(backend, policy="deterministic", factory_scheduling="ready-work",
                              target="automation_science", checkpoint=str(path),
                              resume_controller=True, tick_seconds=0)
    loop.provenance = {"code_revision": deepcopy(source)}
    return loop


def setup(tmp_path, monkeypatch, *, paid=True, source=SOURCE):
    backend = ReceiptBackend()
    path = tmp_path / "state.json"
    producer = controller(backend, tmp_path)
    if paid:
        assert producer.step()["background_job"]
    else:
        producer._save()
        wait = Plan("research-wait", producer.target, "Wait", (
            Step("factory_wait", "research_progress", "study", 1),))
        monkeypatch.setattr("jev_factorio.planning.ready_work.compile_ready_factory",
                            lambda *args: ([wait], ""))
    loop = resume(backend, path, source)
    monkeypatch.setattr("jev_factorio.background.independent_candidates",
                        lambda goal, state, *args: [gather(loop, state)])
    backend.before_dispatch = []
    backend.amounts = iter((6, 7))

    def interrupted(action, parameters):
        assert action == "factory_gather"
        backend.before_dispatch.append(json.loads(path.read_text()))
        backend.calls.append((action, deepcopy(parameters)))
        backend.state.inventory["iron-ore"] = next(backend.amounts)
        raise TimeoutError("synthetic interrupted gather")

    backend.execute = interrupted
    return backend, path, loop


def reconcile(backend, path, source=SOURCE):
    calls = deepcopy(backend.calls)
    first = resume(backend, path, source).step()
    assert first["action"] == "observe" and first["pending"]["polls"] == 1
    record = resume(backend, path, source).step()
    assert record["action"] == "reconcile" and not record["verified"]
    assert backend.calls == calls
    loop = resume(backend, path, source)
    state = loop._observe()
    assert loop.memory.pending is loop.memory.attempt is loop.memory.active_plan is None
    return loop, state


def candidate(loop, state):
    return settled_remainder_plan(gather(loop, state), state, loop.memory,
                                  loop.provenance.get("code_revision"))


@pytest.mark.parametrize("paid", [True, False])
def test_real_write_ahead_and_consecutive_partial_settlements(tmp_path, monkeypatch, paid):
    backend, path, loop = setup(tmp_path, monkeypatch, paid=paid)
    base = gather(loop, backend.state).id
    paid_state = json.loads(path.read_text())
    failures = {}
    original = base
    for before, after in [(0, 6), (6, 7)]:
        record = loop.step()
        assert record["action"] == "factory_gather" and record["pending"]["dispatch"] == "ambiguous"
        checkpoint = backend.before_dispatch[-1]
        assert checkpoint["pending"]["dispatch"] == "prepared"
        start = checkpoint["history"][-1]
        assert start["kind"] == "background_gather_prepared"
        assert start["inventory_before"] == before and start["source_revision"] == SOURCE
        assert checkpoint["attempt"]["dispatch_phases"]["dispatch"]["status"] == "started"
        assert start["attempt_sha256"] == fingerprint({**checkpoint["attempt"], "dispatch_phases": {}})
        assert start["attempt_id"] == record["attempt"]["id"]
        assert start["actor"]["unit_number"] == 9 and start["session_id"] == backend.state.session_id
        assert start["site"] == backend.state.factory["fair_resource_targets"]["iron-ore"]
        loop, state = reconcile(backend, path)
        settled, progress, failed = loop.memory.history[-3:]
        assert settled["kind"] == "background_gather_settled"
        assert settled["outcome"] == "partial_gather_reconciled"
        assert settled["attempt"] == record["attempt"]
        assert settled["inventory_delta"] == after - before
        assert progress["settlement_sha256"] == fingerprint(settled)
        assert progress["observed_inventory"] == after
        assert failed["kind"] == "plan_failed" and failed["plan"] == original
        failures[original] = 1
        assert loop.memory.failures == failures
        assert not loop.memory.attempt_outcomes
        for key in ("background_job", "background_attempt", "background_step", "reservations"):
            assert getattr(loop.memory, key) == paid_state[key]
        original = f"{base}:remainder-quantity:{20 - after}"
        assert candidate(loop, state).id == original
    assert [params["quantity"] for action, params in backend.calls if action == "factory_gather"] == [20, 14]
    loop.memory.failures[base] = 2
    assert candidate(loop, state).id == original
    loop.memory.failures[original] = 2
    assert loop._plan_failure_count(candidate(loop, state)) == 2
    plans, _ = loop._compile_candidates(state)
    assert plans[0].id.startswith("background-wait:" if paid else "research-wait")


@pytest.mark.parametrize("paid", [True, False])
@pytest.mark.parametrize("change", ["valid", "exhausted", "cleared", "legacy", "source", "unpinned",
                                     "actor", "attempt", "receipt", "goal", "missing_failure", "stale"])
def test_public_reload_selects_only_verified_work(tmp_path, monkeypatch, paid, change):
    backend, path, loop = setup(tmp_path, monkeypatch, paid=paid)
    base = gather(loop, loop._observe()).id
    loop.memory.failures[base] = 1
    loop.step()
    reconcile(backend, path)
    data = json.loads(path.read_text())
    assert data["failures"] == {base: 2}
    scoped = base + ":remainder-quantity:14"
    source = SOURCE
    history = data["history"]
    prepared = next(row for row in history if row["kind"] == "background_gather_prepared")
    settled, progress, failed = history[-3:]
    if change == "exhausted":
        data["failures"][scoped] = 2
    elif change == "cleared":
        history.clear()
    elif change == "legacy":
        history.remove(prepared)
        history.remove(settled)
        del progress["settlement_sha256"]
    elif change == "source":
        source = {**SOURCE, "commit": "c" * 40}
    elif change == "unpinned":
        source = None
    elif change == "actor":
        prepared["actor"]["unit_number"] += 1
    elif change == "attempt":
        progress["attempt_id"] = "c" * 32
    elif change == "receipt":
        del progress["settlement_sha256"]
    elif change == "goal":
        history.append(dict(kind="goal_activated", goal=loop.target, tick=backend.state.tick))
    elif change == "missing_failure":
        history.remove(failed)
    elif change == "stale":
        backend.state.inventory["iron-ore"] = 7
    path.write_text(json.dumps(data))
    del backend.execute
    calls = len(backend.calls)
    result = resume(backend, path, source).step()
    saved = json.loads(path.read_text())
    assert result["planning_diagnostics"]["background_gather_boundary"] == (
        "active_job" if paid else "research_wait")
    if change == "valid":
        assert result["decision"]["plan_id"] == scoped and result["verified"]
        assert backend.calls[calls:][0][1]["quantity"] == 14
    else:
        assert result["decision"]["plan_id"].startswith("background-wait:" if paid else "research-wait")
        assert not any(action == "factory_gather" for action, _ in backend.calls[calls:])
    assert saved["failures"] == data["failures"]
    assert saved["history"][:len(history)] == history
    for key in ("background_job", "background_attempt", "background_step"):
        assert saved[key] == data[key]


@pytest.mark.parametrize("change", ["source_missing", "source_changed", "actor", "site", "phase",
                                     "attempt", "before", "prepared_only", "legacy", "unbound",
                                     "older_dispatch", "approach", "entity_lookup"])
def test_reconciliation_cannot_backfill_missing_dispatch_evidence(tmp_path, monkeypatch, change):
    backend, path, loop = setup(tmp_path, monkeypatch, paid=False,
                                source=None if change == "source_missing" else SOURCE)
    original = gather(loop, backend.state)
    loop.step()
    data = json.loads(path.read_text())
    source = SOURCE
    if change == "source_changed":
        source = {**SOURCE, "source_sha256": "c" * 64}
    elif change == "actor":
        backend.state.factory["craft_job_actor"]["unit_number"] += 1
    elif change == "site":
        backend.state.factory["fair_resource_targets"]["iron-ore"]["position"]["x"] += 1
    elif change == "phase":
        data["attempt"]["dispatch_phases"] = {}
    elif change == "attempt":
        data["attempt"]["id"] = "d" * 32
    elif change == "before":
        next(row for row in data["history"] if row["kind"] == "background_gather_prepared")["inventory_before"] = 1
    elif change == "prepared_only":
        data = backend.before_dispatch[0]
    elif change == "older_dispatch":
        failed = data["attempt"]["dispatch_phases"]["dispatch"]
        data = backend.before_dispatch[0]
        started = datetime.fromisoformat(data["attempt"]["started_at_utc"])
        data["attempt"]["dispatch_phases"]["dispatch"] = {
            **failed, "at_utc": (started - timedelta(microseconds=1)).isoformat(),
        }
    elif change in ("approach", "entity_lookup"):
        phases = data["attempt"]["dispatch_phases"]
        phases[change] = {**phases["dispatch"], "stage": change}
    elif change == "legacy":
        data["history"] = [row for row in data["history"] if row["kind"] != "background_gather_prepared"]
    elif change == "unbound":
        backend.state.factory["player_bound"] = False
    path.write_text(json.dumps(data))
    loop, state = reconcile(backend, path, source)
    assert not any(row["kind"] == "background_gather_settled" for row in loop.memory.history)
    assert loop.memory.failures == {original.id: 1}
    assert candidate(loop, state) == gather(loop, state)
    assert len(backend.calls) == 1


@pytest.mark.parametrize("change", ["removed", "duplicate", "unsettled", "wrong_id", "step", "outcome",
                                     "actor", "session", "site", "goal", "source", "stale", "zero",
                                     "wrong_item", "threshold", "same", "float", "annotation", "failure",
                                     "receipt", "replaced_actor", "goal_returned", "newer_success", "runtime"])
def test_checkpoint_witness_rejects_mismatches(tmp_path, monkeypatch, change):
    backend, path, loop = setup(tmp_path, monkeypatch)
    loop.step()
    loop, state = reconcile(backend, path)
    plan = gather(loop, state)
    loop.memory.failures[plan.id] = 2
    history = loop.memory.history
    settled, progress, failed = history[-3:]
    if change == "removed": del history[-3]
    elif change == "duplicate": history.insert(-3, deepcopy(settled))
    elif change == "unsettled": del progress["settlement_sha256"]
    elif change == "wrong_id": progress["attempt_id"] = "e" * 32
    elif change == "step": settled["attempt"]["step_sha256"] = "f" * 64
    elif change == "outcome": settled["outcome"] = "verified"
    elif change == "actor": state.factory["craft_job_actor"]["player_index"] = True
    elif change == "session": state.session_id = "another-session"
    elif change == "site": state.factory["fair_resource_targets"]["iron-ore"]["position"]["y"] += 1
    elif change == "goal": loop.memory.active_goal = "rocket_launch"
    elif change == "source": loop.provenance["code_revision"]["commit"] = "d" * 40
    elif change == "stale": state.inventory["iron-ore"] = 7
    elif change == "zero": state.inventory["iron-ore"] = 0
    elif change == "wrong_item": progress["plan"]["steps"][0]["item"] = "stone"
    elif change == "threshold": progress["plan"]["steps"][0]["threshold"] += 1
    elif change == "same":
        params = {**plan.steps[0].parameters, "quantity": 20}
        plan = replace(plan, steps=(replace(plan.steps[0], parameters=params),))
    elif change == "float": progress["observed_inventory"] = 6.0
    elif change == "annotation": progress["plan"]["materials"] = {"evidence": "claimed"}
    elif change == "failure": failed["plan"] = "different"
    elif change == "receipt":
        settled["attempt"]["receipt"] = "different"
        progress["settlement_sha256"] = fingerprint(settled)
    elif change == "replaced_actor": state.factory["craft_job_actor"]["unit_number"] += 1
    elif change == "goal_returned": loop.memory.event("goal_activated", goal=plan.goal, tick=state.tick)
    elif change == "newer_success": loop.memory.event("step_verified", action="factory_gather", tick=state.tick)
    elif change == "runtime":
        state.factory["acceptance_runtime"] = {**state.factory["craft_job_actor"], "actor_unit": 10}
    before = asdict(loop.memory)
    assert settled_remainder_plan(plan, state, loop.memory, loop.provenance["code_revision"]) == plan
    assert asdict(loop.memory) == before
    assert len(backend.calls) == 2


@pytest.mark.parametrize("changes", [
    {"costs": {"iron-ore": 1}}, {"verification": {"role": "other"}}, {"timeout_ticks": 1},
])
def test_changed_retry_step_keeps_exhausted_canonical_budget(tmp_path, monkeypatch, changes):
    backend, path, loop = setup(tmp_path, monkeypatch)
    loop.step()
    loop, state = reconcile(backend, path)
    plan = gather(loop, state)
    loop.memory.failures[plan.id] = 2
    assert candidate(loop, state).id == f"{plan.id}:remainder-quantity:14"
    changed = replace(plan, steps=(replace(plan.steps[0], **changes),))
    resolved = settled_remainder_plan(changed, state, loop.memory, SOURCE)
    assert resolved == changed
    assert loop._plan_failure_count(resolved) == 2
    assert len(backend.calls) == 2


@pytest.mark.parametrize("amount", [0, 20])
def test_unchanged_or_complete_does_not_settle_as_partial(tmp_path, monkeypatch, amount):
    backend, path, loop = setup(tmp_path, monkeypatch)
    backend.amounts = iter([amount])
    initial = loop.step()
    record = resume(backend, path).step()
    assert not any(row["kind"] == "background_gather_settled" for row in record["history"])
    if amount == 0:
        assert record["pending"]["dispatch"] == "ambiguous"
        assert record["attempt"] == initial["attempt"]
    else:
        assert record["verified"] is True and record["pending"] is None
        assert record["attempt_outcomes"][-1]["id"] == initial["attempt"]["id"]
    assert record["background_job"] == initial["background_job"]
    assert len(backend.calls) == 2


def test_pre_dispatch_observation_must_support_committed_amount(tmp_path, monkeypatch):
    backend, path, loop = setup(tmp_path, monkeypatch, paid=False)

    def unexpected_inventory(current):
        if current.observations == 2:
            current.state.inventory["iron-ore"] = 2

    backend.before_observation = unexpected_inventory
    loop.step()
    assert backend.before_dispatch[0]["active_plan"]["steps"][0]["parameters"]["quantity"] == 20
    loop, state = reconcile(backend, path)
    assert not any(row["kind"].startswith("background_gather_") for row in loop.memory.history)
    assert candidate(loop, state) == gather(loop, state)


def test_failed_settlement_save_restores_exact_pending_attempt(tmp_path, monkeypatch):
    backend, path, loop = setup(tmp_path, monkeypatch, paid=False)
    initial = loop.step()
    assert resume(backend, path).step()["pending"]["polls"] == 1
    loop = resume(backend, path)
    loop._observe()
    original_save = loop.memory.save

    def fail_terminal_save(destination):
        if loop.memory.pending is None:
            assert loop.memory.history[-3]["kind"] == "background_gather_settled"
            raise OSError("synthetic checkpoint failure")
        original_save(destination)

    monkeypatch.setattr(loop.memory, "save", fail_terminal_save)
    with pytest.raises(OSError, match="synthetic checkpoint failure"):
        loop.step()
    checkpoint = json.loads(path.read_text())
    assert checkpoint["attempt"] == initial["attempt"]
    assert not checkpoint["failures"]
    recovered = resume(backend, path).step()
    assert recovered["action"] == "reconcile"
    assert sum(row["kind"] == "background_gather_settled" for row in recovered["history"]) == 1
    assert len(backend.calls) == 1
