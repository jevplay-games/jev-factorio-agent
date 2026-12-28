"""Redirected provider answers remain bound to their durable decision."""
import asyncio
from copy import deepcopy
import json

import httpx
import pytest

from jev_factorio.jev_client import AsyncCloudflareJevClient, AsyncJevClient
from jev_factorio.provider_decision_wal import ProviderDecisionWAL, WALIdentityConflict
from jev_factorio.provider_health import ProviderCircuit
from test_async_provider_wal import QUESTIONS, STATE, _answers, _identity


@pytest.mark.parametrize("provider", ["typesafe", "cloudflare"])
def test_redirected_answer_survives_reload_without_another_charge(tmp_path, provider):
    calls = []
    usage = {"input_tokens": 7, "output_tokens": 3}
    resolved_model = "resolved-model"

    def handler(request):
        calls.append((request.method, request.url, request.content))
        if len(calls) == 1:
            return httpx.Response(307, headers={"Location": "/redirected"}, request=request)
        body = {"answers": _answers(), "usage": usage, "model": resolved_model}
        if provider == "cloudflare":
            body = {"success": True, "result": body}
        return httpx.Response(200, json=body, request=request)

    def make_client(transport):
        if provider == "typesafe":
            return AsyncJevClient(api_key="offline", base_url="https://direct.invalid/systemone",
                                  model="requested-model", transport=transport)
        return AsyncCloudflareJevClient("offline-account", "offline", model="requested-model",
                                       transport=transport)

    async def exercise():
        health_path, wal_path = tmp_path / "health.json", tmp_path / "wal.json"
        wal = ProviderDecisionWAL.initialize(wal_path)
        identity = _identity(provider)
        client = make_client(httpx.MockTransport(handler))
        circuit = ProviderCircuit(client, health_path)
        lease = circuit.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
        try:
            result = await circuit.evaluate_async(STATE, QUESTIONS, identity=identity,
                                                  decision_lease=lease)
        finally:
            await client.aclose()

        assert len(calls) == 2
        assert [call[0] for call in calls] == ["POST", "POST"]
        assert calls[0][1].host == calls[1][1].host
        assert calls[1][1].path == "/redirected"
        assert calls[0][2] == calls[1][2]
        assert json.loads(calls[0][2]) == lease.payload
        assert result.identity == identity
        assert result.answers == _answers()
        assert result.usage == usage
        assert result.requested_model == "requested-model"
        assert result.resolved_model == resolved_model
        assert result.request_payload_sha256 == lease.request_payload_sha256
        with pytest.raises(TypeError):
            result.answers["ready"]["choice"] = "no"
        with pytest.raises(TypeError):
            result.usage["input_tokens"] = 99
        record = lease.inspect()
        assert record.state == "response_received"
        assert record.identity.request_id == identity.request_id
        assert circuit.state["decision_outcome"]["result_sha256"] == record.result_sha256
        wal_bytes, health_bytes = wal_path.read_bytes(), health_path.read_bytes()
        document = json.loads(wal_bytes)
        assert len(document["records"]) == 1

        def fail_on_entry(request):
            pytest.fail("replay must not enter HTTP transport")

        replay_client = make_client(httpx.MockTransport(fail_on_entry))
        replay_circuit = ProviderCircuit(replay_client, health_path)
        reopened_wal = ProviderDecisionWAL(wal_path)
        replay_lease = replay_circuit.prepare_decision_lease(
            reopened_wal, STATE, QUESTIONS, identity=identity)
        try:
            replay = await replay_circuit.evaluate_async(
                STATE, QUESTIONS, identity=identity, decision_lease=replay_lease)
            assert replay == result
            assert replay_lease.inspect() == record
            assert wal_path.read_bytes() == wal_bytes
            assert health_path.read_bytes() == health_bytes

            changed_state = deepcopy(STATE)
            changed_state["tick"] += 1
            changed_lease = replay_circuit.prepare_decision_lease(
                reopened_wal, changed_state, QUESTIONS, identity=identity)
            with pytest.raises(WALIdentityConflict):
                await replay_circuit.evaluate_async(
                    changed_state, QUESTIONS, identity=identity, decision_lease=changed_lease)
            assert wal_path.read_bytes() == wal_bytes
            assert health_path.read_bytes() == health_bytes
            assert len(calls) == 2
        finally:
            await replay_client.aclose()

    asyncio.run(exercise())
