"""Durable failure accounting after a paid transfer is interrupted."""
import json
from dataclasses import asdict, replace

import pytest

from jev_factorio.compatible_recovery import scope
from jev_factorio.memory import CampaignMemory
from jev_factorio.provenance import digest_json
from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.planning.service_visits import service_visit

from test_demand_service import visit_fixture
from test_transfer_nonmutation478 import composed_fle_backend
from attempt_helpers import controller, install_plan


def _saved(path):
    return CampaignMemory.load(path, "receipt-session", "bootstrap_mining")


def _assert_settled(memory, expected_failures, outcome, attempt_id, receipt):
    assert memory.failures == expected_failures
    assert len(memory.attempt_outcomes) == 1
    saved_outcome = memory.attempt_outcomes[0]
    assert saved_outcome["outcome"] == outcome
    assert saved_outcome["id"] == attempt_id
    event = next(row for row in memory.history if row["kind"] == outcome)
    assert event["attempt_id"] == attempt_id
    assert event["receipt"] == receipt
    assert memory.pending is memory.active_plan is memory.attempt is None
    assert not memory.reservations
    assert memory.transfer_failure_attribution is None  # Not an ordinary factory plan.


def test_partial_receipt_failure_accounting_survives_settled_checkpoint_roundtrips(
    monkeypatch, tmp_path
):
    backend = composed_fle_backend(action="factory_insert", capacity=20, accepted=10)
    install_plan(monkeypatch, backend, reserve_transfer=True)
    checkpoint = tmp_path / "checkpoint.json"
    first = controller(tmp_path, backend, max_pending_polls=1)

    dispatched = first.step()

    assert dispatched["action"] == "factory_insert"
    assert first.memory.pending["dispatch"] == "ambiguous"
    assert first.memory.failures == {}
    assert backend.lua.globals().source_count == 10
    assert backend.lua.globals().target_count == 10
    receipt = backend.lua.globals().storage.campaign.receipts[backend.receipt_key]
    assert int(receipt["quantity"]) == 10
    attempt_id = first.memory.attempt["id"]
    assert len(backend.calls) == 1

    resumed = controller(tmp_path, backend, resume=True, max_pending_polls=1)
    reconciled = resumed.step()

    assert reconciled["action"] == "reconcile"
    assert resumed.memory.failures == {"same-plan-id": 1}
    assert len(resumed.memory.attempt_outcomes) == 1
    outcome = resumed.memory.attempt_outcomes[0]
    assert outcome["outcome"] == "partial_transfer_reconciled"
    assert outcome["id"] == attempt_id
    event = next(row for row in resumed.memory.history
                 if row["kind"] == "partial_transfer_reconciled")
    assert event["attempt_id"] == attempt_id
    assert event["receipt"] == backend.receipt_key
    assert event["transferred_quantity"] == 10
    assert resumed.memory.pending is resumed.memory.active_plan is resumed.memory.attempt is None
    assert not resumed.memory.reservations
    assert len(backend.calls) == 1

    settled = _saved(checkpoint)
    _assert_settled(settled, {"same-plan-id": 1},
                    "partial_transfer_reconciled", attempt_id, backend.receipt_key)
    assert backend.lua.globals().source_count == 10
    assert backend.lua.globals().target_count == 10

    settled.save(checkpoint)
    reloaded = _saved(checkpoint)

    _assert_settled(reloaded, {"same-plan-id": 1},
                    "partial_transfer_reconciled", attempt_id, backend.receipt_key)
    assert backend.lua.globals().source_count == 10
    assert backend.lua.globals().target_count == 10
    assert int(backend.lua.globals().storage.campaign.receipts[backend.receipt_key]["quantity"]) == 10
    assert len(backend.calls) == 1


def test_full_receipt_control_preserves_receipt_without_failure(monkeypatch, tmp_path):
    backend = composed_fle_backend(action="factory_insert", capacity=20, accepted=20)
    install_plan(monkeypatch, backend, reserve_transfer=True)
    loop = controller(tmp_path, backend, max_pending_polls=1)

    result = loop.step()

    assert result["action"] == "factory_insert"
    assert result["verified"] is True
    assert backend.lua.globals().source_count == 0
    assert backend.lua.globals().target_count == 20
    receipt = backend.lua.globals().storage.campaign.receipts[backend.receipt_key]
    assert int(receipt["quantity"]) == 20
    assert loop.memory.failures == {}
    assert loop.memory.attempt_outcomes[-1]["outcome"] == "verified"
    assert loop.memory.pending is loop.memory.active_plan is loop.memory.attempt is None
    assert not loop.memory.reservations
    assert len(backend.calls) == 1

    reloaded = _saved(tmp_path / "checkpoint.json")
    assert reloaded.failures == {}
    assert reloaded.attempt_outcomes[-1] == loop.memory.attempt_outcomes[-1]
    assert reloaded.pending is reloaded.active_plan is reloaded.attempt is None
    assert not reloaded.reservations
    assert int(backend.lua.globals().storage.campaign.receipts[backend.receipt_key]["quantity"]) == 20
    assert len(backend.calls) == 1


SCIENCE = "automation-science-pack"
LAB_PLAN = "factory:factory_insert:utility:lab"


def _factory(monkeypatch, *, tick=11, item=SCIENCE, role="utility:lab", unit=19,
             extracting=False, requested=20, accepted=10):
    action = "factory_extract" if extracting else "factory_insert"
    backend = composed_fle_backend(
        action=action, item=item, role=role, unit=unit, tick=tick, capacity=requested,
        accepted=accepted, source=requested, receipt=f"{tick}:{action}:{role}:{item}",
    )

    def compiler(goal, snapshot):
        planner = FactoryPlanner(None, snapshot, goal)
        return [planner._transfer(role, item, requested, extracting)], ""

    monkeypatch.setattr("jev_factorio.controller.compile_plans", compiler)
    return backend


def _dispatch(tmp_path, backend):
    loop = controller(tmp_path, backend, resume=(tmp_path / "checkpoint.json").exists(),
                      max_pending_polls=1)
    assert loop.step()["action"] in {"factory_insert", "factory_extract"}
    assert len(backend.calls) == 1
    return loop.memory


def _settle(tmp_path, backend):
    loop = controller(tmp_path, backend, resume=True, max_pending_polls=1)
    assert loop.step()["action"] == "reconcile"
    assert len(backend.calls) == 1
    return _saved(tmp_path / "checkpoint.json")


def test_production_transfers_keep_original_charges_and_exact_remainders(monkeypatch, tmp_path):
    first = _factory(monkeypatch)
    first_id = _dispatch(tmp_path, first).attempt["id"]
    assert _settle(tmp_path, first).failures == {LAB_PLAN: 1}
    full = _factory(monkeypatch, tick=12, item="iron-plate", accepted=20)
    assert _dispatch(tmp_path, full).failures == {LAB_PLAN: 1}
    second = _factory(monkeypatch, tick=13, requested=10, accepted=3)
    second_id = _dispatch(tmp_path, second).attempt["id"]
    memory = _settle(tmp_path, second)
    assert memory.failures == {LAB_PLAN: 2}
    assert [row["outcome"] for row in memory.attempt_outcomes] == [
        "partial_transfer_reconciled", "verified", "partial_transfer_reconciled"]
    rows = memory.transfer_failure_attribution
    assert [r["failure_number"] for r in rows] == [1, 2]
    assert [r["remaining_quantity"] for r in rows] == [10, 7]
    assert [r["request"]["attempt_id"] for r in rows] == [first_id, second_id]
    assert [r["request"]["receipt"] for r in rows] == [first.receipt_key, second.receipt_key]
    assert [r["native_receipt"]["quantity"] for r in rows] == [10, 3]
    for r in rows:
        assert r["request"]["item"] == SCIENCE
        assert r["request"]["direction"] == "insert"
        assert r["request"]["role"] == "utility:lab"
        assert r["request"]["machine_unit_number"] == 19
    # Attribution is durable even after both bounded diagnostic windows roll off.
    memory.attempt_outcomes.clear()
    memory.history.clear()
    checkpoint = tmp_path / "checkpoint.json"
    memory.save(checkpoint)
    assert _saved(checkpoint).transfer_failure_attribution == rows
    copper = _factory(monkeypatch, tick=14, item="copper-plate", requested=7, accepted=7)
    memory = _dispatch(tmp_path, copper)
    assert memory.failures == {LAB_PLAN: 2}
    assert memory.attempt_outcomes[-1]["outcome"] == "verified"
    assert len(copper.calls) == 1
    assert _saved(tmp_path / "checkpoint.json").failures == {LAB_PLAN: 2}

    retry = _factory(monkeypatch, tick=15, requested=7)
    assert controller(tmp_path, retry, resume=True).step()["status"] == "blocked"
    assert retry.calls == []


def _two_zero_receipt_science_charges(monkeypatch, tmp_path):
    first = _factory(monkeypatch, tick=11, accepted=0)
    first_id = _dispatch(tmp_path, first).attempt["id"]
    first_memory = _settle(tmp_path, first)
    second = _factory(monkeypatch, tick=12, accepted=0)
    second_id = _dispatch(tmp_path, second).attempt["id"]
    second_memory = _settle(tmp_path, second)
    assert first_memory.failures == {LAB_PLAN: 1}
    assert second_memory.failures == {LAB_PLAN: 2}
    rows = second_memory.transfer_failure_attribution
    assert [row["request"]["attempt_id"] for row in rows] == [first_id, second_id]
    assert [row["request"]["receipt"] for row in rows] == [first.receipt_key, second.receipt_key]
    assert [row["native_receipt"]["quantity"] for row in rows] == [0, 0]
    assert [row["request"]["item"] for row in rows] == [SCIENCE, SCIENCE]
    assert [row["request"]["machine_unit_number"] for row in rows] == [19, 19]
    return second_memory


def test_zero_receipt_charges_are_scoped_to_the_original_machine_unit(monkeypatch, tmp_path):
    _two_zero_receipt_science_charges(monkeypatch, tmp_path)
    different_unit = _factory(monkeypatch, tick=13, unit=20, accepted=0)
    memory = _dispatch(tmp_path, different_unit)
    assert memory.failures == {LAB_PLAN: 2}
    assert len(different_unit.calls) == 1

    old_unit_dir = tmp_path / "old-unit"
    old_unit_dir.mkdir()
    _two_zero_receipt_science_charges(monkeypatch, old_unit_dir)
    same_unit = _factory(monkeypatch, tick=13, unit=19, accepted=0)
    loop = controller(old_unit_dir, same_unit, resume=True, max_pending_polls=1)
    assert loop.step()["status"] == "blocked"
    assert not same_unit.calls
    assert _saved(old_unit_dir / "checkpoint.json").failures == {LAB_PLAN: 2}


def test_legacy_zero_receipt_charges_still_block_different_copper(monkeypatch, tmp_path):
    _two_zero_receipt_science_charges(monkeypatch, tmp_path)
    checkpoint = tmp_path / "checkpoint.json"
    memory = _saved(checkpoint)
    memory.transfer_failure_attribution = None
    memory.save(checkpoint)
    copper = _factory(monkeypatch, tick=13, item="copper-plate", unit=20, accepted=0)
    loop = controller(tmp_path, copper, resume=True, max_pending_polls=1)
    assert loop.step()["status"] == "blocked"
    assert not copper.calls
    assert _saved(checkpoint).failures == {LAB_PLAN: 2}


@pytest.mark.parametrize("drift", ["unit", "actor", "unchanged"])
def test_interrupted_copper_selection_revalidates_both_observations_on_resume(monkeypatch, tmp_path, drift):
    _two_zero_receipt_science_charges(monkeypatch, tmp_path)
    copper = _factory(monkeypatch, tick=13, item="copper-plate", unit=19, accepted=0)
    loop = controller(tmp_path, copper, resume=True, max_pending_polls=1)
    observe = loop._observe

    def interrupt_before_dispatch(stage="observe"):
        if stage == "pre_dispatch_observe":
            raise RuntimeError("interrupted before dispatch")
        return observe(stage)

    monkeypatch.setattr(loop, "_observe", interrupt_before_dispatch)
    with pytest.raises(RuntimeError, match="interrupted before dispatch"):
        loop.step()
    assert not copper.calls
    if drift == "unit":
        copper.state.factory["entities"][copper.role]["unit_number"] += 1
    elif drift == "actor":
        copper.state.factory["acceptance_runtime"]["actor_unit"] += 1
    resumed = controller(tmp_path, copper, resume=True, max_pending_polls=1)
    if drift == "unchanged":
        assert resumed.step()["action"] == "factory_insert"
        assert len(copper.calls) == 1
    else:
        resumed.step()
        assert not copper.calls
    assert _saved(tmp_path / "checkpoint.json").failures == {LAB_PLAN: 2}


@pytest.mark.parametrize("accepted", [0, 6])
def test_extract_receipt_preserves_identity_and_source_delta(monkeypatch, tmp_path, accepted):
    backend = _factory(monkeypatch, item="iron-plate", role="other:lab", unit=21,
                       extracting=True, accepted=accepted)
    _dispatch(tmp_path, backend)
    memory = _settle(tmp_path, backend)
    row, = memory.transfer_failure_attribution
    assert memory.failures == {"factory:factory_extract:other:lab": 1}
    assert row["native_receipt"] == {"item": "iron-plate", "role": "other:lab",
                                     "unit_number": 21, "extracting": True,
                                     "quantity": accepted, "tick": 11}
    assert row["source_before"] == 20
    assert row["source_after"] == row["remaining_quantity"] == 20 - accepted


def test_surplus_source_is_not_outstanding_work_and_scope_binds_receipt(monkeypatch, tmp_path):
    backend = _factory(monkeypatch, requested=17, accepted=4)
    backend.lua.globals().source_count = 45
    checkpoint = tmp_path / "checkpoint.json"
    legacy = asdict(CampaignMemory("receipt-session", "bootstrap_mining", failures={LAB_PLAN: 1}))
    legacy["version"] = 1
    for key in ("attempt", "attempt_outcomes", "transfer_failure_attribution"):
        del legacy[key]
    checkpoint.write_text(json.dumps(legacy))
    migrated = _saved(checkpoint)
    assert migrated.failures == {LAB_PLAN: 1}
    assert migrated.transfer_failure_attribution is None
    old_scope = asdict(migrated)
    for key in ("two_stage_decision", "planner_fault_recovery", "transfer_failure_attribution"):
        del old_scope[key]
    assert scope(migrated)["state_sha256"] == digest_json(old_scope)

    _dispatch(tmp_path, backend)
    memory = _settle(tmp_path, backend)
    row, = memory.transfer_failure_attribution
    assert memory.failures == {LAB_PLAN: 2}
    assert row["failure_number"] == 2
    assert (row["source_before"], row["source_after"], row["remaining_quantity"]) == (45, 41, 13)
    original = scope(memory)
    memory.transfer_failure_attribution = None
    assert scope(memory)["state_sha256"] != original["state_sha256"]
    assert scope(memory)["failures_sha256"] == original["failures_sha256"]


def test_pending_proof_must_match_step_and_rpc_boundary(monkeypatch, tmp_path):
    backend = _factory(monkeypatch)
    _dispatch(tmp_path, backend)
    checkpoint = tmp_path / "checkpoint.json"
    for change in (lambda a: a["transfer_source"]["request"].update(quantity=18),
                   lambda a: a["transfer_source"]["request"].update(item="copper-plate"),
                   lambda a: a["dispatch_phases"].pop("transfer_rpc")):
        data = json.loads(checkpoint.read_bytes())
        change(data["attempt"])
        with pytest.raises(ValueError):
            CampaignMemory.from_bytes(json.dumps(data).encode(), "receipt-session", "bootstrap_mining")
    assert _settle(tmp_path, backend).failures == {LAB_PLAN: 1}


@pytest.mark.parametrize("accepted", [0, 10])
@pytest.mark.parametrize("rolled_off", [None, "history", "attempt_outcomes"])
def test_retained_receipt_binds_original_attempt_on_reload(monkeypatch, tmp_path, accepted, rolled_off):
    backend = _factory(monkeypatch, accepted=accepted)
    attempt_id = _dispatch(tmp_path, backend).attempt["id"]
    memory = _settle(tmp_path, backend)
    checkpoint = tmp_path / "checkpoint.json"
    if rolled_off:
        getattr(memory, rolled_off).clear()
        memory.save(checkpoint)
    reloaded = _saved(checkpoint)
    row, = reloaded.transfer_failure_attribution
    assert row["request"]["attempt_id"] == attempt_id
    row["request"]["attempt_id"] = "0" * 32 if attempt_id != "0" * 32 else "1" * 32
    reloaded.save(checkpoint)
    with pytest.raises(ValueError):
        _saved(checkpoint)


def test_consistent_arithmetic_cannot_rewrite_retained_paid_history(monkeypatch, tmp_path):
    backend = _factory(monkeypatch)
    _dispatch(tmp_path, backend)
    _settle(tmp_path, backend)
    data = json.loads((tmp_path / "checkpoint.json").read_bytes())
    row, = data["transfer_failure_attribution"]
    row["native_receipt"]["quantity"] = 9
    row.update(source_after=11, remaining_quantity=11)
    with pytest.raises(ValueError):
        CampaignMemory.from_bytes(json.dumps(data).encode(), "receipt-session", "bootstrap_mining")


@pytest.mark.parametrize("drift", ["actor", "source", "receipt", "unit", "legacy", "role", "direction"])
def test_no_attribution_without_matching_evidence(monkeypatch, tmp_path, drift):
    backend = _factory(monkeypatch)
    _dispatch(tmp_path, backend)
    checkpoint = tmp_path / "checkpoint.json"
    if drift == "actor":
        backend.state.factory["acceptance_runtime"]["actor_unit"] += 1
    elif drift == "source":
        backend.lua.globals().source_count += 1
    elif drift == "receipt":
        backend.lua.globals().storage.campaign.receipts[backend.receipt_key]["item"] = "iron-plate"
    elif drift == "role":
        backend.lua.globals().storage.campaign.receipts[backend.receipt_key]["role"] = "other:lab"
    elif drift == "direction":
        backend.lua.globals().storage.campaign.receipts[backend.receipt_key]["extracting"] = True
    elif drift == "unit":
        backend.state.factory["entities"][backend.role]["unit_number"] += 1
    else:
        memory = _saved(checkpoint)
        memory.attempt.pop("transfer_source")
        memory.failures[LAB_PLAN] = 1
        memory.save(checkpoint)
    controller(tmp_path, backend, resume=True, max_pending_polls=1).step()
    saved = _saved(checkpoint)
    assert saved.transfer_failure_attribution is None
    assert len(backend.calls) == 1
    if drift in {"receipt", "unit", "role", "direction"}:
        assert saved.pending and not saved.failures
    else:
        assert saved.failures == {LAB_PLAN: 2 if drift == "legacy" else 1}
    assert "transfer_failure_attribution" not in json.loads(checkpoint.read_bytes())


def test_source_checkpoint_failure_prevents_native_payment(monkeypatch, tmp_path):
    backend = _factory(monkeypatch)
    original = CampaignMemory.save

    def interrupt(memory, path):
        if (memory.attempt or {}).get("transfer_source"):
            assert memory.attempt["dispatch_phases"]["transfer_rpc"]["status"] == "started"
            raise OSError("source checkpoint failed")
        original(memory, path)

    loop = controller(tmp_path, backend)
    monkeypatch.setattr(CampaignMemory, "save", interrupt)
    with pytest.raises(OSError, match="source checkpoint failed"):
        loop.step()
    with pytest.raises(RuntimeError, match="persistence failed"):
        loop.step()
    pending = _saved(tmp_path / "checkpoint.json")
    assert "transfer_source" not in pending.attempt
    assert "transfer_rpc" not in pending.attempt["dispatch_phases"]
    assert not pending.failures and pending.transfer_failure_attribution is None
    assert backend.calls == [] and backend.lua.globals().mutator_calls == 0


def test_same_tick_zero_receipt_is_settled_only_once(monkeypatch, tmp_path):
    backend = _factory(monkeypatch, accepted=0)
    attempt_id = _dispatch(tmp_path, backend).attempt["id"]
    settled = _settle(tmp_path, backend)
    assert settled.attempt_outcomes[-1]["outcome"] == "zero_effect_transfer_reconciled"
    checkpoint = tmp_path / "checkpoint.json"

    # Keep both the planner tick and Lua receipt table unchanged across restarts.
    for _ in range(2):
        result = controller(tmp_path, backend, resume=True, max_pending_polls=1).step()
        assert result["action"] == "observe" and result["status"] == "running"
    saved = _saved(checkpoint)
    assert len(backend.calls) == 1
    assert saved.pending is saved.attempt is saved.active_plan is None
    assert not saved.reservations
    assert saved.failures == {LAB_PLAN: 1}
    assert saved.attempt_outcomes == settled.attempt_outcomes
    assert saved.transfer_failure_attribution == settled.transfer_failure_attribution
    assert [e["attempt_id"] for e in saved.history
            if e["kind"] == "zero_effect_transfer_reconciled"] == [attempt_id]

    # A later tick still has the original remaining attempt, not a fresh budget.
    retry = _factory(monkeypatch, tick=12, accepted=0)
    _dispatch(tmp_path, retry)
    assert _settle(tmp_path, retry).failures == {LAB_PLAN: 2}
    assert controller(tmp_path, retry, resume=True).step()["status"] == "blocked"
    assert len(retry.calls) == 1


@pytest.mark.parametrize("retained", ["transfer_failure_attribution", "attempt_outcomes", "history"])
def test_settlement_blocks_reuse_even_if_native_receipt_is_absent(monkeypatch, tmp_path, retained):
    backend = _factory(monkeypatch, accepted=0)
    _dispatch(tmp_path, backend)
    settled = _settle(tmp_path, backend)
    if retained != "transfer_failure_attribution":
        settled.transfer_failure_attribution = None
    if retained != "attempt_outcomes":
        settled.attempt_outcomes.clear()
    if retained != "history":
        settled.history.clear()
    checkpoint = tmp_path / "checkpoint.json"
    settled.save(checkpoint)
    backend.lua.globals().storage.campaign.receipts[backend.receipt_key] = None
    assert controller(tmp_path, backend, resume=True).step()["action"] == "observe"
    assert len(backend.calls) == 1
    assert _saved(checkpoint).failures == {LAB_PLAN: 1}


def test_same_tick_service_visit_zero_receipt_does_not_charge_twice(monkeypatch, tmp_path):
    state, _, _, planner, first = visit_fixture()
    visit = service_visit(planner, first)
    assert len(visit.steps) == 3
    step = visit.steps[0]
    params = step.parameters
    backend = composed_fle_backend(
        action=step.action, role=params["role"], item=params["item"], receipt=params["receipt"],
        tick=state.tick, unit=state.factory["entities"][params["role"]]["unit_number"],
        capacity=params["quantity"], source=params["quantity"], accepted=0,
    )
    monkeypatch.setattr("jev_factorio.controller.compile_plans",
                        lambda goal, snapshot: ([replace(visit, goal=goal)], ""))
    attempt_id = _dispatch(tmp_path, backend).attempt["id"]
    settled = _settle(tmp_path, backend)
    assert settled.failures == {visit.id: 1}

    for _ in range(2):
        result = controller(tmp_path, backend, resume=True).step()
        saved = _saved(tmp_path / "checkpoint.json")
        _assert_settled(saved, {visit.id: 1}, "zero_effect_transfer_reconciled", attempt_id,
                        backend.receipt_key)
        assert result["action"] == "observe" and result["status"] == "running"
        assert result["decision"] is None
        assert len(backend.calls) == 1


def test_receipt_arriving_after_selection_prevents_dispatch(monkeypatch, tmp_path):
    backend = _factory(monkeypatch, accepted=0)
    loop = controller(tmp_path, backend)
    observe = backend.observe

    def observe_with_late_receipt():
        snapshot = observe()
        if loop.memory and loop.memory.active_plan:
            snapshot.factory["receipts"][backend.receipt_key] = {
                "role": backend.role, "item": backend.item, "unit_number": 19,
                "quantity": 0, "extracting": False, "tick": snapshot.tick,
            }
        return snapshot

    backend.observe = observe_with_late_receipt
    assert loop.step()["action"] == "observe"
    assert not backend.calls
    saved = _saved(tmp_path / "checkpoint.json")
    assert saved.failures == {}
    assert saved.pending is saved.attempt is saved.active_plan is None
    assert not saved.reservations and not saved.attempt_outcomes


def test_selected_async_collision_stays_held_across_resume_without_dispatch(tmp_path):
    import asyncio
    from test_async_controller import IdentifiedMockFLEBackend, OfflineFLEAsyncMock, _controller

    state, _, _, planner, first = visit_fixture()
    visit = replace(service_visit(planner, first), goal="stockpile_fuel")
    params = visit.steps[-1].parameters
    backend = IdentifiedMockFLEBackend()
    backend.tick = state.tick
    client = OfflineFLEAsyncMock()
    observe = backend.observe

    def observe_visit():
        snapshot = observe()
        snapshot.factory["entities"] = state.factory["entities"]
        if client.calls:
            snapshot.factory["receipts"] = {params["receipt"]: {
                "role": params["role"], "item": params["item"], "extracting": False,
                "unit_number": state.factory["entities"][params["role"]]["unit_number"],
                "quantity": 0, "tick": snapshot.tick,
            }}
        return snapshot

    backend.observe = observe_visit
    held = None
    for resume in (False, True):
        loop, _, _ = _controller(tmp_path, backend=backend, client=client, resume=resume)
        loop._work_candidates = lambda snapshot: ([visit], "")
        result = asyncio.run(loop.step_async())
        assert result["action"] == "observe" and client.calls == 1
        assert loop.memory.active_plan is not None
        assert loop.memory.pending is None
        assert not loop.memory.failures and not loop.memory.attempt_outcomes
        lineage, = loop._async_plan_lineage_entries()
        assert lineage["state"] != "abandoned"
        assert lineage.get("terminal") is None
        if held is not None:
            assert loop.memory.active_plan == held
        held = json.loads(json.dumps(loop.memory.active_plan, allow_nan=False))


@pytest.mark.parametrize("accepted", [0, 10])
def test_pending_attempt_cannot_claim_an_already_settled_receipt(monkeypatch, tmp_path, accepted):
    backend = _factory(monkeypatch, accepted=accepted)
    pending = _dispatch(tmp_path, backend)
    settled = _settle(tmp_path, backend)
    checkpoint = tmp_path / "checkpoint.json"

    # Model the old controller's ambiguous duplicate checkpoint, before it
    # incorrectly reconciled the earlier receipt. No new source was captured.
    pending.attempt.pop("transfer_source")
    pending.attempt["id"] = "0" * 32
    pending.failures = settled.failures
    pending.transfer_failure_attribution = settled.transfer_failure_attribution
    pending.save(checkpoint)
    for _ in range(2):
        result = controller(tmp_path, backend, resume=True, max_pending_polls=1).step()
        saved = _saved(checkpoint)
        assert result["status"] == "uncertain"
        assert saved.pending == pending.pending and saved.attempt == pending.attempt
        assert saved.reservations == pending.reservations
        assert saved.failures == {LAB_PLAN: 1}
        assert saved.transfer_failure_attribution == settled.transfer_failure_attribution
        assert not saved.attempt_outcomes
        assert len(backend.calls) == 1


def test_preflight_rejection_cannot_create_a_receipt(monkeypatch, tmp_path):
    backend = _factory(monkeypatch)
    backend.lua.globals().target_capacity = 0
    controller(tmp_path, backend).step()
    saved = _saved(tmp_path / "checkpoint.json")
    assert saved.attempt_outcomes[-1]["outcome"] == "transfer_preflight_rejected"
    assert saved.failures == {LAB_PLAN: 1}
    assert saved.transfer_failure_attribution is None
    assert backend.lua.globals().mutator_calls == 0

    # A same-tick replan may propose the same key; only the actual receipt binds it.
    backend.lua.globals().target_capacity = 20
    retry = controller(tmp_path, backend, resume=True, max_pending_polls=1)
    assert retry.step()["action"] == "factory_insert"
    attempt_id = retry.memory.attempt["id"]
    assert controller(tmp_path, backend, resume=True).step()["action"] == "reconcile"
    assert len(backend.calls) == 2
    settled = _saved(tmp_path / "checkpoint.json")
    row, = settled.transfer_failure_attribution
    assert row["request"]["receipt"] == saved.attempt_outcomes[-1]["receipt"]
    assert row["request"]["attempt_id"] == attempt_id
    assert row["failure_number"] == settled.failures[LAB_PLAN] == 2


def test_attribution_is_atomic_with_charge_and_rejects_invalid_proof(monkeypatch, tmp_path):
    backend = _factory(monkeypatch)
    checkpoint = tmp_path / "checkpoint.json"
    CampaignMemory("receipt-session", "bootstrap_mining", failures={LAB_PLAN: 1}).save(checkpoint)
    attempt_id = _dispatch(tmp_path, backend).attempt["id"]
    original = CampaignMemory.save

    def interrupt(memory, path):
        if memory.transfer_failure_attribution:
            raise OSError("interrupted settlement")
        original(memory, path)

    loop = controller(tmp_path, backend, resume=True)
    with monkeypatch.context() as patch:
        patch.setattr(CampaignMemory, "save", interrupt)
        with pytest.raises(OSError, match="interrupted settlement"):
            loop.step()
    assert _saved(checkpoint).attempt["id"] == attempt_id
    assert _saved(checkpoint).failures == {LAB_PLAN: 1}
    with pytest.raises(RuntimeError, match="persistence failed"):
        loop.step()
    settled = _settle(tmp_path, backend)
    assert settled.failures == {LAB_PLAN: 2}
    row, = settled.transfer_failure_attribution
    assert row["failure_number"] == 2
    assert row["request"]["attempt_id"] == attempt_id
    for change in (lambda r: r.update(remaining_quantity=11),
                   lambda r: r.update(failure_number=3),
                   lambda r: r["request"].update(item="copper-plate"),
                   lambda r: r["native_receipt"].update(unit_number=19.0),
                   lambda r: r.update(source_before=True),
                   lambda r: r["request"].update(actor_unit_number=8)):
        data = json.loads(checkpoint.read_bytes())
        change(data["transfer_failure_attribution"][0])
        with pytest.raises(ValueError):
            CampaignMemory.from_bytes(json.dumps(data).encode(), "receipt-session", "bootstrap_mining")
    settled.transfer_failure_attribution.append(row)
    settled.save(checkpoint)
    with pytest.raises(ValueError):
        _saved(checkpoint)
