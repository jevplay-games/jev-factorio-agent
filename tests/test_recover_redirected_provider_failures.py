"""Redirected provider calls retain their durable decision across restart."""
import asyncio

import httpx
import pytest

from jev_factorio.async_provider import RequestIdentity
from jev_factorio.jev_client import AsyncJevClient
from jev_factorio.provider_decision_wal import ProviderDecisionWAL, WALAmbiguousRequest
from jev_factorio.provider_health import ProviderBlocked, ProviderCircuit


STATE = {"tick": 42}
QUESTIONS = {"ready": {"type": "choice", "criteria": {"yes": "ready"}}}
ANSWER = {"ready": {"type": "choice", "choice": "yes",
                    "probabilities": {"yes": 1.0}, "confidence": 1.0}}
IDENTITY = RequestIdentity(session_id="session", actor_id="actor",
                           observation_id="observation", decision_id="decision",
                           request_id="12345678-1234-4234-8234-123456789abc")


def client(handler):
    return AsyncJevClient(api_key="offline", base_url="https://provider.invalid/first",
                          transport=httpx.MockTransport(handler))


def assert_hops(entries):
    assert [(method, path) for method, path, _ in entries] == [
        ("POST", "/first"), ("POST", "/second")]
    assert entries[0][2] == entries[1][2]


@pytest.mark.parametrize("error_type", [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout])
def test_redirect_failure_is_ambiguous_and_never_resent(tmp_path, error_type):
    entries = []

    def handler(request):
        entries.append((request.method, request.url.path, request.content))
        if request.url.path == "/first":
            return httpx.Response(307, headers={"Location": "/second"}, request=request)
        raise error_type("offline", request=request)

    async def exercise():
        health_path, wal_path = tmp_path / "health.json", tmp_path / "wal.json"
        wal = ProviderDecisionWAL.initialize(wal_path)
        first_client = client(handler)
        first = ProviderCircuit(first_client, health_path, clock=lambda: 1000.0)
        lease = first.prepare_decision_lease(wal, STATE, QUESTIONS, identity=IDENTITY)
        try:
            with pytest.raises(ProviderBlocked) as blocked:
                await first.evaluate_async(STATE, QUESTIONS, identity=IDENTITY, decision_lease=lease)
            assert blocked.value.called is True
            assert blocked.value.identity == IDENTITY
            assert blocked.value.delivery_phase == "may_have_been_sent"
            record = lease.inspect()
            assert record.state == "ambiguous"
            assert record.phase == "may_have_been_sent"
            assert record.identity.request_id == IDENTITY.request_id
            assert first.state["attempts"] == 1
            assert first.state["in_flight"] is None
            assert_hops(entries)
        finally:
            await first_client.aclose()

        restarted_client = client(handler)
        restarted = ProviderCircuit(restarted_client, health_path, clock=lambda: 1000.0)
        reopened = ProviderDecisionWAL(wal_path)
        resumed = restarted.prepare_decision_lease(reopened, STATE, QUESTIONS, identity=IDENTITY)
        try:
            assert resumed.inspect() == record
            with pytest.raises(WALAmbiguousRequest):
                reopened.recover_response(resumed.identity, resumed.wal_request)
            assert_hops(entries)
            for _ in range(2):
                with pytest.raises(ProviderBlocked) as blocked:
                    await restarted.evaluate_async(STATE, QUESTIONS, identity=IDENTITY,
                                                   decision_lease=resumed)
                assert blocked.value.delivery_phase == "may_have_been_sent"
                assert restarted.state["attempts"] == 1
                assert resumed.inspect() == record
                assert_hops(entries)
        finally:
            await restarted_client.aclose()

    asyncio.run(exercise())


def test_successful_redirect_replays_saved_answer_after_restart(tmp_path):
    entries = []

    def handler(request):
        entries.append((request.method, request.url.path, request.content))
        if request.url.path == "/first":
            return httpx.Response(307, headers={"Location": "/second"}, request=request)
        return httpx.Response(200, json={"answers": ANSWER, "model": "resolved"}, request=request)

    async def exercise():
        health_path, wal_path = tmp_path / "health.json", tmp_path / "wal.json"
        wal = ProviderDecisionWAL.initialize(wal_path)
        first_client = client(handler)
        first = ProviderCircuit(first_client, health_path, clock=lambda: 1000.0)
        lease = first.prepare_decision_lease(wal, STATE, QUESTIONS, identity=IDENTITY)
        try:
            result = await first.evaluate_async(STATE, QUESTIONS, identity=IDENTITY,
                                                decision_lease=lease)
            record = lease.inspect()
            assert result.identity == IDENTITY
            assert result.answers["ready"]["choice"] == "yes"
            assert result.request_payload_sha256 == lease.request_payload_sha256
            assert record.state == "response_received"
            assert record.identity.request_id == IDENTITY.request_id
            assert first.state["decision_outcome"]["result_sha256"] == record.result_sha256
            assert_hops(entries)
        finally:
            await first_client.aclose()

        restarted_client = client(handler)
        restarted = ProviderCircuit(restarted_client, health_path, clock=lambda: 1000.0)
        reopened = ProviderDecisionWAL(wal_path)
        resumed = restarted.prepare_decision_lease(reopened, STATE, QUESTIONS, identity=IDENTITY)
        try:
            assert reopened.recover_response(resumed.identity, resumed.wal_request) == record
            assert_hops(entries)
            replay = await restarted.evaluate_async(STATE, QUESTIONS, identity=IDENTITY,
                                                    decision_lease=resumed)
            assert replay == result
            assert replay.identity == IDENTITY
            assert resumed.inspect() == record
            assert_hops(entries)
        finally:
            await restarted_client.aclose()

    asyncio.run(exercise())
