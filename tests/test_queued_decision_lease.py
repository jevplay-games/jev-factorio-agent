"""A queued WAL-bound decision cannot be mistaken for a sent request."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from uuid import uuid4

import httpx
import pytest

from jev_factorio.async_provider import (
    AsyncProviderCancelled,
    AsyncProviderLocalError,
    RequestIdentity,
)
from jev_factorio.jev_client import AsyncJevClient
from jev_factorio.provider_decision_wal import ProviderDecisionWAL
from jev_factorio.provider_health import ProviderCircuit


QUESTIONS = {"ready": {"type": "choice", "criteria": {"yes": "ready"}}}
ANSWERS = {"ready": {"type": "choice", "choice": "yes",
                     "probabilities": {"yes": 1.0}, "confidence": 1.0}}


def identity(label):
    return RequestIdentity(
        session_id="session-" + label, actor_id="actor-" + label,
        observation_id="observation-" + label, decision_id="decision-" + label,
        request_id=str(uuid4()),
    )


def test_cancel_queued_lease_restores_health_and_never_resends(tmp_path):
    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()
        queued = asyncio.Event()
        requests = []

        async def handler(request):
            requests.append(json.loads(request.content)["state"]["actor"])
            if len(requests) == 1:
                entered.set()
                await release.wait()
            return httpx.Response(200, json={"answers": ANSWERS}, request=request)

        client = AsyncJevClient(
            api_key="offline", transport=httpx.MockTransport(handler),
            max_concurrency=1, max_queue=1,
        )
        # Observe the actual condition wait after admission has registered a waiter.
        condition_wait = client._condition.wait

        async def observe_wait():
            queued.set()
            return await condition_wait()

        client._condition.wait = observe_wait
        health_path = tmp_path / "health.json"
        wal_path = tmp_path / "decisions.json"
        wal = ProviderDecisionWAL.initialize(wal_path)
        circuit = ProviderCircuit(client, health_path, clock=lambda: 1000.0)
        circuit.state.update(
            phase="cooldown", incident_id=str(uuid4()), category="service_network",
            attempts=1, first_failure_at=900.0, next_probe_at=950.0,
            budget_category="service_network", budget_limit=8,
        )
        circuit._save()
        initial_health = deepcopy(circuit.state)
        active_identity = identity("independent")
        decision_identity = identity("queued")
        decision_state = {"actor": "queued"}
        lease = circuit.prepare_decision_lease(
            wal, decision_state, QUESTIONS, identity=decision_identity,
        )
        active = asyncio.create_task(client.evaluate(
            {"actor": "independent"}, QUESTIONS, identity=active_identity,
        ))
        pending = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            pending = asyncio.create_task(circuit.evaluate_async(
                decision_state, QUESTIONS, identity=decision_identity, decision_lease=lease,
            ))
            await asyncio.wait_for(queued.wait(), 2)
            assert client._active == 1 and client._waiting == 1
            assert requests == ["independent"]
            assert lease.inspect().state == "reserved"
            assert circuit.state["in_flight"]["request_id"] == decision_identity.request_id
            assert circuit.state["attempts"] == 2
            assert json.loads(health_path.read_text())["in_flight"] == circuit.state["in_flight"]

            pending.cancel()
            with pytest.raises(AsyncProviderCancelled) as cancelled:
                await pending
            assert cancelled.value.identity == decision_identity
            assert cancelled.value.delivery_phase == "not_sent"
            assert cancelled.value.may_have_been_sent is False
            record = lease.inspect()
            assert (record.state, record.phase, record.error_category) == (
                "failed", "not_sent", "local_admission",
            )
            assert circuit.state == initial_health
            assert json.loads(health_path.read_text()) == initial_health
            assert client._active == 1 and client._waiting == 0
            assert requests == ["independent"]

            reopened_wal = ProviderDecisionWAL(wal_path)
            reopened_circuit = ProviderCircuit(client, health_path, clock=lambda: 1000.0)
            reopened_lease = reopened_circuit.prepare_decision_lease(
                reopened_wal, decision_state, QUESTIONS, identity=decision_identity,
            )
            assert reopened_lease.inspect() == record
            with pytest.raises(AsyncProviderLocalError) as refused:
                await reopened_circuit.evaluate_async(
                    decision_state, QUESTIONS, identity=decision_identity,
                    decision_lease=reopened_lease,
                )
            assert refused.value.delivery_phase == "not_sent"
            assert reopened_circuit.state == initial_health
            assert requests == ["independent"]

            release.set()
            first_result = await asyncio.wait_for(active, 2)
            assert first_result.identity == active_identity
            fresh_identity = identity("fresh")
            fresh_state = {"actor": "fresh"}
            fresh_lease = reopened_circuit.prepare_decision_lease(
                reopened_wal, fresh_state, QUESTIONS, identity=fresh_identity,
            )
            result = await asyncio.wait_for(reopened_circuit.evaluate_async(
                fresh_state, QUESTIONS, identity=fresh_identity, decision_lease=fresh_lease,
            ), 2)
            assert result.identity == fresh_identity
            assert result.answers["ready"]["choice"] == "yes"
            assert fresh_lease.inspect().state == "response_received"
            assert reopened_circuit.state["in_flight"] is None
            assert reopened_circuit.state["phase"] == "healthy"
            assert reopened_circuit.state["attempts"] == 0
            assert requests == ["independent", "fresh"]
        finally:
            release.set()
            for task in (pending, active):
                if task is not None and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
            await client.aclose()

    asyncio.run(exercise())
