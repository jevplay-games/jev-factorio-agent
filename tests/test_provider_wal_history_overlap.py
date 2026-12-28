"""Admission limits apply throughout the durable global event history."""

import pytest

from jev_factorio import provider_decision_wal as module
from jev_factorio.provider_decision_wal import (
    MAY_HAVE_BEEN_SENT, NOT_SENT, RESPONSE_RECEIVED, ProviderDecisionIdentity,
    ProviderDecisionWAL, WALIntegrityError,
)


def identity(number, actor="actor", session="session"):
    return ProviderDecisionIdentity(session, actor, f"observation-{number}",
                                    f"decision-{number}", "mock", "model",
                                    f"request-{number}")


def reserve(wal, item, number):
    wal.reserve(item, {"number": number})


def fail(wal, item, number, phase=NOT_SENT):
    category = "local_admission" if phase == NOT_SENT else "unknown_outcome"
    wal.record_error(item, {"number": number}, category, phase)


def save(wal, item, number):
    request = {"number": number}
    wal.mark_may_have_been_sent(item, request)
    return wal.save_response(item, request, {
        "answers": {}, "usage": None, "requested_model": "model", "resolved_model": None,
    })


def reject_without_writes(path, item):
    original = path.read_bytes()
    wal = ProviderDecisionWAL(path)
    with pytest.raises(WALIntegrityError):
        wal.inspect(item, {"number": 0})
    assert path.read_bytes() == original
    with pytest.raises(WALIntegrityError):
        wal.reserve(identity(99), {"number": 99})
    assert path.read_bytes() == original


@pytest.mark.parametrize("first_state", ["reserved", "sent", "saved", "ambiguous"])
def test_settled_overlap_still_violates_actor_limit(tmp_path, monkeypatch, first_state):
    path = tmp_path / "wal.json"
    wal = ProviderDecisionWAL.initialize(path)
    first, second = identity(0), identity(1)
    with monkeypatch.context() as relaxed:
        relaxed.setattr(module, "MAX_ACTIVE_PER_ACTOR", 2)
        reserve(wal, first, 0)
        saved = None
        if first_state == "saved":
            saved = save(wal, first, 0)
        elif first_state in {"sent", "ambiguous"}:
            wal.mark_may_have_been_sent(first, {"number": 0})
            if first_state == "ambiguous":
                fail(wal, first, 0, MAY_HAVE_BEEN_SENT)
        reserve(wal, second, 1)
        fail(wal, second, 1)
        if first_state == "saved":
            wal.consume_response(first, {"number": 0}, saved.result_sha256)
        elif first_state == "reserved":
            fail(wal, first, 0)
        elif first_state == "sent":
            fail(wal, first, 0, RESPONSE_RECEIVED)
    reject_without_writes(path, first)


def test_settled_global_overlap_still_violates_unresolved_limit(tmp_path, monkeypatch):
    path = tmp_path / "wal.json"
    wal = ProviderDecisionWAL.initialize(path)
    with monkeypatch.context() as relaxed:
        relaxed.setattr(module, "MAX_UNRESOLVED_RECORDS", module.MAX_UNRESOLVED_RECORDS + 1)
        items = [identity(i, actor=f"actor-{i}") for i in range(module.MAX_UNRESOLVED_RECORDS)]
        for number, item in enumerate(items):
            reserve(wal, item, number)
        for number, item in enumerate(items):
            fail(wal, item, number)
    reject_without_writes(path, items[0])


def test_legal_interleaving_and_sequential_reuse(tmp_path):
    path = tmp_path / "wal.json"
    wal = ProviderDecisionWAL.initialize(path)
    first, other, next_item = identity(0), identity(1, actor="other"), identity(2)
    reserve(wal, first, 0)
    reserve(wal, other, 1)
    saved = save(wal, first, 0)
    fail(wal, other, 1)
    wal.consume_response(first, {"number": 0}, saved.result_sha256)
    reserve(wal, next_item, 2)
    reopened = ProviderDecisionWAL(path)
    assert reopened.inspect(first, {"number": 0}).state == "consumed"
    assert reopened.inspect(next_item, {"number": 2}).state == "reserved"
