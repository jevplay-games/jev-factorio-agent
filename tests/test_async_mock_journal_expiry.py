"""Mock deadline checks after durable decision send admission."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from jev_factorio import jev_client as jev_client_module, provider_decision_wal
from jev_factorio.async_provider import (
    AsyncProviderDeadlineExceeded, AsyncProviderLocalError, NOT_SENT, RequestIdentity,
)
from jev_factorio.jev_client import AsyncMockJevClient, MockJevClient
from jev_factorio.provider_decision_wal import ProviderDecisionWAL
from jev_factorio.provider_health import ProviderBlocked, ProviderCircuit


STATE = {"tick": 42}
QUESTIONS = {"ready": {"type": "choice", "criteria": {"yes": "ready"}}}
ANSWERS = {"ready": {"type": "choice", "choice": "yes",
                     "probabilities": {"yes": 1.0}, "confidence": 1.0}}


def setup_call(tmp_path, monkeypatch, elapsed):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(jev_client_module, "time",
                        SimpleNamespace(monotonic=lambda: clock.now))
    calls = []

    def evaluate(self, state, questions):
        calls.append((state, questions))
        return deepcopy(ANSWERS)

    monkeypatch.setattr(MockJevClient, "evaluate", evaluate)
    client = AsyncMockJevClient()
    wal = ProviderDecisionWAL.initialize(tmp_path / "wal.json")
    circuit = ProviderCircuit(client, tmp_path / "health.json")
    identity = RequestIdentity("session", "actor", "observation", "decision")
    lease = circuit.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
    mark = type(lease).mark_may_have_been_sent

    def delayed_mark(current_lease):
        record = mark(current_lease)
        clock.now += elapsed
        return record

    monkeypatch.setattr(type(lease), "mark_may_have_been_sent", delayed_mark)
    return client, wal, circuit, identity, lease, calls


@pytest.mark.parametrize("elapsed", [10.0, 11.0])
def test_expiry_after_admission_is_durably_not_sent(tmp_path, monkeypatch, elapsed):
    async def exercise():
        client, wal, circuit, identity, lease, calls = setup_call(
            tmp_path, monkeypatch, elapsed)
        before = deepcopy(circuit.state)
        with pytest.raises(AsyncProviderDeadlineExceeded) as raised:
            await circuit.evaluate_async(STATE, QUESTIONS, identity=identity,
                                         decision_lease=lease, deadline=110.0)
        assert raised.value.delivery_phase == NOT_SENT
        assert not calls
        assert circuit.state == before
        reopened = ProviderCircuit(client, tmp_path / "health.json")
        assert reopened.state == before
        recovered = reopened.prepare_decision_lease(
            ProviderDecisionWAL(wal.path), STATE, QUESTIONS, identity=identity)
        record = recovered.inspect()
        assert (record.state, record.phase, record.error_category) == (
            "failed", NOT_SENT, "local_admission")
        with pytest.raises(AsyncProviderLocalError):
            await reopened.evaluate_async(STATE, QUESTIONS, identity=identity,
                                          decision_lease=recovered)
        assert not calls

    asyncio.run(exercise())


@pytest.mark.parametrize("deadline,elapsed", [(110.0, 6.0), (None, 20.0)])
def test_remaining_time_and_no_deadline_run_mock_and_save_response(
        tmp_path, monkeypatch, deadline, elapsed):
    async def exercise():
        client, wal, circuit, identity, lease, calls = setup_call(
            tmp_path, monkeypatch, elapsed)
        result = await circuit.evaluate_async(STATE, QUESTIONS, identity=identity,
                                              decision_lease=lease, deadline=deadline)
        assert len(calls) == 1
        assert result.answers["ready"]["choice"] == "yes"
        reopened = ProviderCircuit(client, tmp_path / "health.json")
        recovered = reopened.prepare_decision_lease(
            ProviderDecisionWAL(wal.path), STATE, QUESTIONS, identity=identity)
        assert recovered.inspect().state == "response_received"
        assert recovered.recover_result() == result

    asyncio.run(exercise())


def test_failed_not_sent_recording_preserves_ambiguity_after_restart(
        tmp_path, monkeypatch):
    async def exercise():
        client, wal, _circuit, identity, lease, calls = setup_call(
            tmp_path, monkeypatch, 10.0)
        atomic = provider_decision_wal.atomic_json

        def fail_failure_write(path, value):
            if path == wal.path and value.get("last_sequence") == 3:
                raise OSError("injected failure persistence error")
            return atomic(path, value)

        monkeypatch.setattr(provider_decision_wal, "atomic_json", fail_failure_write)
        with pytest.raises(OSError, match="injected failure"):
            await _circuit.evaluate_async(STATE, QUESTIONS, identity=identity,
                                          decision_lease=lease, deadline=110.0)
        assert not calls
        record = ProviderDecisionWAL(wal.path).inspect(lease.identity, lease.wal_request)
        assert record.state == "may_have_been_sent"
        reopened = ProviderCircuit(client, tmp_path / "health.json")
        assert reopened.state["in_flight"] is not None
        recovered = reopened.prepare_decision_lease(
            ProviderDecisionWAL(wal.path), STATE, QUESTIONS, identity=identity)
        monkeypatch.setattr(provider_decision_wal, "atomic_json", atomic)
        with pytest.raises(ProviderBlocked):
            await reopened.evaluate_async(STATE, QUESTIONS, identity=identity,
                                          decision_lease=recovered)
        assert recovered.inspect().state == "ambiguous"
        assert not calls

    asyncio.run(exercise())
