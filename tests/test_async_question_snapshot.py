"""Leased replies are validated against the questions actually sent."""
import asyncio
from copy import deepcopy
import json
from uuid import uuid4

import httpx
import pytest

from jev_factorio.async_provider import (
    AsyncProviderPayloadError, RequestIdentity, request_payload_sha256,
)
from jev_factorio.jev_client import AsyncCloudflareJevClient, AsyncJevClient
from jev_factorio.provider_decision_wal import ProviderDecisionWAL
from jev_factorio.provider_health import ProviderCircuit


@pytest.mark.parametrize("provider", ["typesafe", "cloudflare"])
@pytest.mark.parametrize("reply_choice", ["sent", "mutated"])
def test_leased_reply_uses_sent_question_snapshot(tmp_path, provider, reply_choice):
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        requests = []
        questions = {"ready": {"type": "choice", "criteria": {"sent": "original"}}}
        original = deepcopy(questions)
        state = {"tick": 42}
        selected = reply_choice
        answers = {"ready": {"type": "choice", "choice": selected,
                             "probabilities": {selected: 1.0}, "confidence": 1.0}}

        async def handler(request):
            requests.append(request)
            entered.set()
            await release.wait()
            result = {"answers": answers, "model": "resolved"}
            body = result if provider == "typesafe" else {"success": True, "result": result}
            return httpx.Response(200, json=body, request=request)

        def make_client():
            transport = httpx.MockTransport(handler)
            if provider == "typesafe":
                return AsyncJevClient(api_key="offline", model="requested", transport=transport)
            return AsyncCloudflareJevClient("offline", "offline", model="requested",
                                            transport=transport)

        identity = RequestIdentity(session_id="session", actor_id="actor",
                                   observation_id="observation", decision_id="decision",
                                   request_id=str(uuid4()))
        wal = ProviderDecisionWAL.initialize(tmp_path / "wal.json")
        health_path = tmp_path / "health.json"
        client = make_client()
        circuit = ProviderCircuit(client, health_path)
        lease = circuit.prepare_decision_lease(wal, state, questions, identity=identity)
        expected_digest = request_payload_sha256(client.prepare_decision_payload(state, original))
        lease.reserve()
        task = asyncio.create_task(client.evaluate(
            state, questions, identity=identity, decision_lease=lease))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            payload = json.loads(requests[0].content)
            sent_questions = payload["questions"] if provider == "typesafe" else payload["input"]["questions"]
            assert sent_questions == original
            assert request_payload_sha256(payload) == expected_digest == lease.request_payload_sha256
            questions["ready"]["criteria"].pop("sent")
            questions["ready"]["criteria"]["mutated"] = "changed"
            release.set()
            if reply_choice == "sent":
                result = await task
                assert result.request_payload_sha256 == expected_digest
                assert result.requested_model == "requested"
                assert result.answers["ready"]["choice"] == "sent"
                assert lease.inspect().state == "response_received"
            else:
                with pytest.raises(AsyncProviderPayloadError):
                    await task
                record = lease.inspect()
                assert record.state == "failed"
                assert record.phase == "response_received"
                assert record.result is None
        finally:
            release.set()
            if not task.done():
                await task
            await client.aclose()

        restarted_client = make_client()
        try:
            restarted = ProviderCircuit(restarted_client, health_path)
            recovered_lease = restarted.prepare_decision_lease(wal, state, original, identity=identity)
            assert recovered_lease.request_payload_sha256 == expected_digest
            if reply_choice == "sent":
                recovered = recovered_lease.recover_result()
                assert recovered == result
                assert recovered.request_payload_sha256 == expected_digest
            else:
                assert recovered_lease.inspect().state == "failed"
                assert recovered_lease.inspect().result is None
            assert len(requests) == 1
        finally:
            await restarted_client.aclose()

    asyncio.run(exercise())
