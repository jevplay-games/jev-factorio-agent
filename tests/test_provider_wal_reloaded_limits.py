"""Reloaded ledgers must enforce the same limits as reservation."""

import pytest

from jev_factorio import provider_decision_wal as module
from jev_factorio.provider_decision_wal import (
    MAY_HAVE_BEEN_SENT, NOT_SENT, ProviderDecisionIdentity, ProviderDecisionWAL,
    WALCapacityError, WALIntegrityError,
)


def binding(number, *, session="session", actor="actor", observation="observation"):
    return ProviderDecisionIdentity(session, actor, observation, f"decision-{number}",
                                    "mock", "model", f"request-{number}")


def payload(number):
    return {"number": number}


def add(wal, number, state, **identity):
    item = binding(number, **identity)
    request = payload(number)
    wal.reserve(item, request)
    if state in {"sent", "ambiguous", "saved", "consumed"}:
        wal.mark_may_have_been_sent(item, request)
    if state in {"saved", "consumed"}:
        result = {"answers": {}, "usage": None, "requested_model": "model",
                  "resolved_model": None}
        saved = wal.save_response(item, request, result)
        if state == "consumed":
            wal.consume_response(item, request, saved.result_sha256)
    elif state == "failed":
        wal.record_error(item, request, "local_admission", NOT_SENT)
    elif state == "ambiguous":
        wal.record_error(item, request, "unknown_outcome", MAY_HAVE_BEEN_SENT)
    return item


def reject_without_writes(path, item):
    original = path.read_bytes()
    reopened = ProviderDecisionWAL(path)
    with pytest.raises(WALIntegrityError):
        reopened.inspect(item, payload(0))
    assert path.read_bytes() == original
    with pytest.raises(WALIntegrityError):
        reopened.reserve(binding(99), payload(99))
    assert path.read_bytes() == original


@pytest.mark.parametrize("first", ["reserved", "sent", "ambiguous", "saved"])
@pytest.mark.parametrize("second", ["reserved", "sent", "ambiguous", "saved"])
def test_reloaded_actor_active_limit(tmp_path, monkeypatch, first, second):
    path = tmp_path / "ledger.json"
    wal = ProviderDecisionWAL.initialize(path)
    with monkeypatch.context() as relaxed:
        relaxed.setattr(module, "MAX_ACTIVE_PER_ACTOR", 2)
        item = add(wal, 0, first, observation="observation-0")
        add(wal, 1, second, observation="observation-1")
    reject_without_writes(path, item)


@pytest.mark.parametrize("history", ["failed", "consumed"])
def test_reloaded_observation_budget_includes_terminal_history(tmp_path, monkeypatch, history):
    path = tmp_path / "ledger.json"
    wal = ProviderDecisionWAL.initialize(path)
    with monkeypatch.context() as relaxed:
        relaxed.setattr(module, "MAX_REQUESTS_PER_OBSERVATION", 4)
        for number in range(4):
            add(wal, number, history)
    reject_without_writes(path, binding(0))


def test_exact_budget_sequential_settlement_and_grouping(tmp_path):
    path = tmp_path / "ledger.json"
    wal = ProviderDecisionWAL.initialize(path)
    add(wal, 0, "failed")
    add(wal, 1, "consumed")
    active = add(wal, 2, "saved")
    add(wal, 3, "reserved", actor="other")
    add(wal, 4, "reserved", session="other")
    reopened = ProviderDecisionWAL(path)
    assert reopened.recover_response(active, payload(2)).state == "response_received"
    before = path.read_bytes()
    with pytest.raises(WALCapacityError):
        reopened.reserve(binding(5, observation="next"), payload(5))
    assert path.read_bytes() == before
    saved = reopened.inspect(active, payload(2))
    reopened.consume_response(active, payload(2), saved.result_sha256)
    before = path.read_bytes()
    with pytest.raises(WALCapacityError):
        reopened.reserve(binding(6), payload(6))
    assert path.read_bytes() == before
    assert reopened.reserve(binding(7, observation="next"), payload(7)).state == "reserved"
