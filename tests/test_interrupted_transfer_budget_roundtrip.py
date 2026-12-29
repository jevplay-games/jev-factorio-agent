"""Durable failure accounting after a paid transfer is interrupted."""
from jev_factorio.memory import CampaignMemory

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
