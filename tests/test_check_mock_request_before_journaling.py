"""A mock lease must bind the exact request before any WAL transition."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import time
from uuid import uuid4

import pytest

from jev_factorio.async_provider import (
    AsyncProviderDeadlineExceeded, RequestIdentity, request_payload_sha256,
)
from jev_factorio.jev_client import AsyncMockJevClient, MockJevClient
from jev_factorio.provider_decision_wal import ProviderDecisionWAL
from jev_factorio.provider_health import ProviderCircuit


STATE = {"tick": 1, "inventory": {"coal": 3}}
QUESTIONS = {"ready": {"type": "choice", "criteria": {"yes": "ready"}, "weight": 1}}


def prepare(tmp_path):
    client = AsyncMockJevClient()
    wal = ProviderDecisionWAL.initialize(tmp_path / "wal.json")
    circuit = ProviderCircuit(client, tmp_path / "health.json")
    identity = RequestIdentity(session_id="session", actor_id="actor",
                               observation_id="observation", decision_id="decision",
                               request_id=str(uuid4()))
    lease = circuit.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
    lease.reserve()
    return client, wal, identity, lease


@pytest.mark.parametrize("change", ["session_id", "actor_id", "observation_id",
                                    "decision_id", "request_id", "state",
                                    "state_numeric_type", "question", "question_numeric_type", "model"])
def test_mismatch_leaves_reserved_wal_and_does_not_evaluate(tmp_path, monkeypatch, change):
    client, wal, identity, lease = prepare(tmp_path)
    before = wal.path.read_bytes()
    state, questions = deepcopy(STATE), deepcopy(QUESTIONS)
    if change in {"session_id", "actor_id", "observation_id", "decision_id", "request_id"}:
        identity = replace(identity, **{change: str(uuid4())})
    elif change == "state":
        state["inventory"]["coal"] = 4
    elif change == "state_numeric_type":
        state["tick"] = 1.0
    elif change == "question":
        questions["ready"]["criteria"]["yes"] = "changed"
    elif change == "question_numeric_type":
        questions["ready"]["weight"] = 1.0
    else:
        client.model = "different"
    calls = []
    monkeypatch.setattr(MockJevClient, "evaluate", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="transport payload differs"):
        asyncio.run(client.evaluate(state, questions, identity=identity, decision_lease=lease))
    assert not calls
    assert wal.path.read_bytes() == before
    assert lease.inspect().state == "reserved"


def test_matching_request_saves_recovers_and_uses_snapshot(tmp_path, monkeypatch):
    client, wal, identity, lease = prepare(tmp_path)
    questions = deepcopy(QUESTIONS)
    original_evaluate = MockJevClient.evaluate
    calls = []

    def evaluate(self, state, frozen_questions):
        calls.append(deepcopy(frozen_questions))
        questions["ready"]["criteria"] = {"no": "changed"}
        return original_evaluate(self, state, frozen_questions)

    monkeypatch.setattr(MockJevClient, "evaluate", evaluate)
    result = asyncio.run(client.evaluate(STATE, questions, identity=identity, decision_lease=lease))
    assert calls == [QUESTIONS]
    assert result.answers["ready"]["choice"] == "yes"
    assert result.request_payload_sha256 == request_payload_sha256(lease.payload)
    assert lease.inspect().state == "response_received"
    restarted = ProviderCircuit(client, tmp_path / "health.json").prepare_decision_lease(
        ProviderDecisionWAL(wal.path), STATE, QUESTIONS, identity=identity)
    assert restarted.recover_result() == result


def test_unleased_mock_remains_available():
    client = AsyncMockJevClient()
    identity = RequestIdentity(session_id="session", actor_id="actor",
                               observation_id="observation", decision_id="decision",
                               request_id=str(uuid4()))
    result = asyncio.run(client.evaluate(STATE, QUESTIONS, identity=identity))
    assert result.answers["ready"]["choice"] == "yes"


def test_mismatched_expired_request_preserves_reservation(tmp_path, monkeypatch):
    client, wal, identity, lease = prepare(tmp_path)
    before = wal.path.read_bytes()
    calls = []
    monkeypatch.setattr(MockJevClient, "evaluate", lambda *args: calls.append(args))
    with pytest.raises(ValueError, match="transport payload differs"):
        asyncio.run(client.evaluate({"tick": 2}, QUESTIONS, identity=identity,
                                    deadline=time.monotonic() - 1, decision_lease=lease))
    assert calls == []
    assert wal.path.read_bytes() == before
    assert lease.inspect().state == "reserved"


def test_matching_expired_request_records_not_sent(tmp_path, monkeypatch):
    client, _, identity, lease = prepare(tmp_path)
    calls = []
    monkeypatch.setattr(MockJevClient, "evaluate", lambda *args: calls.append(args))
    with pytest.raises(AsyncProviderDeadlineExceeded):
        asyncio.run(client.evaluate(STATE, QUESTIONS, identity=identity,
                                    deadline=time.monotonic() - 1, decision_lease=lease))
    assert calls == []
    assert lease.inspect().state == "failed"
    assert lease.inspect().phase == "not_sent"
