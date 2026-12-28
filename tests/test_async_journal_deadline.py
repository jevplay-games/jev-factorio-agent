"""Deadline accounting across the durable provider send admission."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest

from jev_factorio import async_provider, provider_decision_wal
from jev_factorio.async_provider import (
    AsyncProviderDeadlineExceeded, AsyncProviderLocalError, NOT_SENT, RequestIdentity,
)
from jev_factorio.jev_client import AsyncJevClient
from jev_factorio.provider_decision_wal import ProviderDecisionWAL
from jev_factorio.provider_health import ProviderBlocked, ProviderCircuit


STATE = {"tick": 42}
QUESTIONS = {"ready": {"type": "choice", "criteria": {"yes": "ready"}}}
ANSWERS = {"ready": {"type": "choice", "choice": "yes",
                     "probabilities": {"yes": 1.0}, "confidence": 1.0}}


def setup_call(tmp_path, monkeypatch, elapsed):
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(async_provider, "time", SimpleNamespace(monotonic=lambda: clock.now))
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"answers": ANSWERS, "model": "resolved"})

    client = AsyncJevClient(api_key="offline", transport=httpx.MockTransport(handler))
    wal = ProviderDecisionWAL.initialize(tmp_path / "wal.json")
    circuit = ProviderCircuit(client, tmp_path / "health.json")
    identity = RequestIdentity("session", "actor", "observation", "decision")
    lease = circuit.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
    mark = wal.mark_may_have_been_sent

    def delayed_mark(*args, **kwargs):
        record = mark(*args, **kwargs)
        clock.now += elapsed
        return record

    monkeypatch.setattr(wal, "mark_may_have_been_sent", delayed_mark)
    return client, wal, circuit, identity, lease, calls


@pytest.mark.parametrize("elapsed", [10.0, 11.0])
def test_deadline_during_journal_write_is_durably_not_sent(tmp_path, monkeypatch, elapsed):
    async def exercise():
        client, wal, circuit, identity, lease, calls = setup_call(tmp_path, monkeypatch, elapsed)
        before = deepcopy(circuit.state)
        try:
            with pytest.raises(AsyncProviderDeadlineExceeded) as raised:
                await circuit.evaluate_async(STATE, QUESTIONS, identity=identity,
                                             decision_lease=lease, deadline=110.0)
            assert raised.value.delivery_phase == NOT_SENT
            assert not calls
            assert client._active == 0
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
        finally:
            await client.aclose()
    asyncio.run(exercise())


def test_remaining_budget_after_journal_write_and_saved_response(tmp_path, monkeypatch):
    async def exercise():
        client, wal, circuit, identity, lease, calls = setup_call(tmp_path, monkeypatch, 6.0)
        real_wait_for = asyncio.wait_for
        budgets = []

        async def capture_wait_for(awaitable, timeout):
            budgets.append(timeout)
            return await real_wait_for(awaitable, timeout)

        monkeypatch.setattr(async_provider.asyncio, "wait_for", capture_wait_for)
        try:
            result = await circuit.evaluate_async(STATE, QUESTIONS, identity=identity,
                                                  decision_lease=lease, deadline=110.0)
            assert budgets == [4.0]
            assert len(calls) == 1
            assert client._active == 0
            reopened = ProviderCircuit(client, tmp_path / "health.json")
            recovered = reopened.prepare_decision_lease(
                ProviderDecisionWAL(wal.path), STATE, QUESTIONS, identity=identity)
            record = recovered.inspect()
            assert record.state == "response_received"
            assert reopened.state["in_flight"] is None
            assert reopened.state["decision_outcome"]["result_sha256"] == record.result_sha256
            assert await reopened.evaluate_async(STATE, QUESTIONS, identity=identity,
                                                 decision_lease=recovered) == result
            assert len(calls) == 1
        finally:
            await client.aclose()
    asyncio.run(exercise())


def test_failed_not_sent_persistence_preserves_ambiguity_on_restart(tmp_path, monkeypatch):
    async def exercise():
        client, wal, circuit, identity, lease, calls = setup_call(tmp_path, monkeypatch, 10.0)
        atomic = provider_decision_wal.atomic_json

        def fail_failure_write(path, value):
            if path == wal.path and value.get("last_sequence") == 3:
                raise OSError("injected failure persistence error")
            return atomic(path, value)

        monkeypatch.setattr(provider_decision_wal, "atomic_json", fail_failure_write)
        try:
            with pytest.raises(OSError, match="injected failure"):
                await circuit.evaluate_async(STATE, QUESTIONS, identity=identity,
                                             decision_lease=lease, deadline=110.0)
            assert not calls
            assert client._active == 0
            assert ProviderDecisionWAL(wal.path).inspect(lease.identity, lease.wal_request).state == "may_have_been_sent"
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
        finally:
            await client.aclose()
    asyncio.run(exercise())
