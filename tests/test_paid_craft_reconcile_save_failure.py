"""Reconcile the original paid craft across an ambiguous checkpoint write."""
from copy import deepcopy

import pytest

from jev_factorio import checkpoint_io
from jev_factorio.background import BackgroundMemory
from test_background_work import controller
from test_compatible_source_recovery import NEW, migrate, setup


def load(path, original):
    return BackgroundMemory.load(path, original.memory.session_id, original.memory.target)


def assert_history_preserved(memory, migrated):
    assert memory.compatible_source_recoveries == migrated.compatible_source_recoveries
    assert memory.blocked_recovery == migrated.blocked_recovery
    assert memory.blocked_recovery["source_revision"] == NEW
    assert memory.failures == migrated.failures
    assert memory.attempt_outcomes[:len(migrated.attempt_outcomes)] == migrated.attempt_outcomes
    assert memory.history[:len(migrated.history)] == migrated.history


def completion_rows(memory, attempt_id, receipt):
    outcomes = [row for row in memory.attempt_outcomes
                if row["id"] == attempt_id and row["outcome"] == "verified"]
    events = [event for event in memory.history
              if event["kind"] == "background_job_completed" and event["job"] == receipt]
    return outcomes, events


@pytest.mark.parametrize("after_replace", [False, True], ids=["before-replace", "after-replace"])
def test_reconcile_completion_storage_failure_preserves_paid_craft(tmp_path, monkeypatch, after_replace):
    backend, original, path, authority = setup(tmp_path, monkeypatch)
    migrated = migrate(path, authority)
    calls = deepcopy(backend.calls)
    attempt_id = migrated.background_attempt["id"]
    receipt = migrated.background_job["parameters"]["receipt"]
    assert len(calls) == 1 and calls[0][0] == "factory_craft_job"

    running = controller(backend, tmp_path, resume=True)
    result = running.reconcile_only()
    assert result["background_state"] == "pending"
    pending = load(path, original)
    assert_history_preserved(pending, migrated)
    assert pending.background_job == migrated.background_job
    assert pending.background_attempt == migrated.background_attempt
    assert pending.background_step == migrated.background_step
    assert completion_rows(pending, attempt_id, receipt) == ([], [])
    before = path.read_bytes()

    backend.complete()
    replace = checkpoint_io.os.replace
    failures = []

    def fail_once(source, destination):
        if not failures:
            failures.append(True)
            if after_replace:
                replace(source, destination)
            raise OSError("injected reconciliation storage failure")
        return replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(checkpoint_io.os, "replace", fail_once)
        with pytest.raises(OSError, match="injected reconciliation storage failure"):
            running.reconcile_only()
    assert failures == [True]
    assert backend.calls == calls

    # Inspect the actual durable pathname before constructing another controller.
    persisted = load(path, original)
    assert_history_preserved(persisted, migrated)
    outcomes, events = completion_rows(persisted, attempt_id, receipt)
    if after_replace:
        assert path.read_bytes() != before
        assert persisted.background_job is None and persisted.background_attempt is None
        assert persisted.background_step is None
        assert len(outcomes) == len(events) == 1
    else:
        assert path.read_bytes() == before
        assert persisted.background_job == pending.background_job
        assert persisted.background_attempt == pending.background_attempt
        assert persisted.background_step == pending.background_step
        assert outcomes == events == []

    resumed = controller(backend, tmp_path, resume=True)
    result = resumed.reconcile_only()
    assert result["background_state"] == ("none" if after_replace else "verified_completed")
    assert result["verified_attempt_added"] is (not after_replace)
    final = load(path, original)
    assert_history_preserved(final, migrated)
    assert final.background_job is None and final.background_attempt is None
    assert final.background_step is None
    outcomes, events = completion_rows(final, attempt_id, receipt)
    assert len(outcomes) == len(events) == 1
    assert backend.calls == calls
    assert resumed.reconcile_only()["verified_attempt_added"] is False
    again = load(path, original)
    assert completion_rows(again, attempt_id, receipt) == (outcomes, events)
    assert backend.calls == calls


def test_mismatched_completion_receipt_does_not_credit_migrated_pending_craft(tmp_path, monkeypatch):
    backend, original, path, authority = setup(tmp_path, monkeypatch)
    migrated = migrate(path, authority)
    calls = deepcopy(backend.calls)
    resumed = controller(backend, tmp_path, resume=True)
    assert resumed.reconcile_only()["background_state"] == "pending"
    pending = load(path, original)
    backend.complete()
    backend.state.factory["craft_job"]["id"] = "different-native-receipt"

    result = resumed.reconcile_only()
    persisted = load(path, original)
    assert result["background_state"] == "uncertain"
    assert result["verified_attempt_added"] is False
    assert persisted.status == "uncertain"
    assert persisted.background_attempt == pending.background_attempt
    assert persisted.background_step == pending.background_step
    assert persisted.background_job["parameters"] == pending.background_job["parameters"]
    assert persisted.attempt_outcomes == pending.attempt_outcomes
    assert_history_preserved(persisted, migrated)
    assert completion_rows(persisted, pending.background_attempt["id"],
                           pending.background_job["parameters"]["receipt"]) == ([], [])
    assert backend.calls == calls
