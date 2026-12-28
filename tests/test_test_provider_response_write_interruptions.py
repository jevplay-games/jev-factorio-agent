"""Response-WAL write interruptions through the public leased provider path."""
import asyncio
from dataclasses import replace
import json
import os
import stat
from uuid import uuid4

import httpx
import pytest

from jev_factorio import provider_decision_wal as wal_module
from jev_factorio.async_provider import RequestIdentity
from jev_factorio.jev_client import AsyncJevClient
from jev_factorio.provider_decision_wal import (
    ProviderDecisionWAL, WALAmbiguousRequest, WALIdentityConflict,
)
from jev_factorio.provider_health import ProviderBlocked, ProviderCircuit


STATE = {"tick": 42, "inventory": {"coal": 3}}
QUESTIONS = {"ready": {"type": "choice", "criteria": {"yes": "ready"}}}
ANSWERS = {"ready": {"type": "choice", "choice": "yes",
                     "probabilities": {"yes": 1.0}, "confidence": 1.0}}


@pytest.mark.parametrize("failure", [
    "file_sync",
    pytest.param(
        "directory_sync",
        marks=pytest.mark.skipif(os.name != "posix", reason="Directory fsync requires POSIX"),
    ),
    "none",
])
def test_response_write_interruption_restarts_without_resending(tmp_path, monkeypatch, failure):
    calls = []
    injections = []
    real_atomic = wal_module.atomic_json
    real_fsync = os.fsync

    def handler(request):
        calls.append(request)
        return httpx.Response(200, request=request, json={
            "answers": ANSWERS, "usage": {"input_tokens": 3}, "model": "resolved"})

    def interrupt_response(path, document):
        # Only intercept the response transition, never reservation or dispatch.
        is_response = any(
            record["events"][-1]["kind"] == "response_saved"
            for record in document["records"]
        )
        if not is_response or failure == "none":
            return real_atomic(path, document)

        def interrupt_sync(fd):
            mode = os.fstat(fd).st_mode
            target = stat.S_ISREG(mode) if failure == "file_sync" else stat.S_ISDIR(mode)
            if target:
                injections.append(failure)
                raise OSError("injected response " + failure)
            return real_fsync(fd)

        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", interrupt_sync)
            return real_atomic(path, document)

    async def exercise():
        wal_path = tmp_path / "decision.json"
        health_path = tmp_path / "health.json"
        wal = ProviderDecisionWAL.initialize(wal_path)
        identity = RequestIdentity(
            session_id="session", actor_id="actor", observation_id="observation",
            decision_id="decision", request_id=str(uuid4()))

        def client():
            return AsyncJevClient(api_key="offline", model="requested",
                                  transport=httpx.MockTransport(handler))

        first_client = client()
        circuit = ProviderCircuit(first_client, health_path, clock=lambda: 1000.0)
        lease = circuit.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
        monkeypatch.setattr(wal_module, "atomic_json", interrupt_response)
        try:
            if failure == "none":
                original = await circuit.evaluate_async(
                    STATE, QUESTIONS, identity=identity, decision_lease=lease)
            else:
                with pytest.raises(OSError, match="injected response " + failure):
                    await circuit.evaluate_async(
                        STATE, QUESTIONS, identity=identity, decision_lease=lease)
        finally:
            monkeypatch.setattr(wal_module, "atomic_json", real_atomic)
            await first_client.aclose()
        assert len(calls) == 1
        assert injections == ([] if failure == "none" else [failure])

        # Reopen both owners and inspect on-disk evidence before any retry.
        reopened = ProviderDecisionWAL(wal_path)
        record = reopened.inspect(lease.identity, lease.wal_request)
        health = json.loads(health_path.read_text())
        expected = "may_have_been_sent" if failure == "file_sync" else "response_received"
        assert record.state == expected
        if failure == "none":
            assert health["in_flight"] is None
            assert health["decision_outcome"]["result_sha256"] == record.result_sha256
        else:
            assert health["in_flight"]["decision_binding"] == lease.binding()
            assert health.get("decision_outcome") is None
        assert health["attempts"] == 0

        if failure == "file_sync":
            with pytest.raises(WALAmbiguousRequest):
                reopened.recover_response(lease.identity, lease.wal_request)
        else:
            saved = reopened.recover_response(lease.identity, lease.wal_request)
            assert saved.result["answers"]["ready"]["choice"] == "yes"
            assert saved.result["usage"]["input_tokens"] == 3
            wal_before_refusals = wal_path.read_bytes()
            health_before_refusals = health_path.read_bytes()
            for changed_identity in (
                replace(lease.identity, request_id=str(uuid4())),
                replace(lease.identity, model_id="other-model"),
                replace(lease.identity, actor_id="other-actor"),
            ):
                with pytest.raises(WALIdentityConflict):
                    reopened.recover_response(changed_identity, lease.wal_request)
            changed_request = dict(lease.wal_request, provider_payload_sha256="0" * 64)
            with pytest.raises(WALIdentityConflict):
                reopened.recover_response(lease.identity, changed_request)
            assert wal_path.read_bytes() == wal_before_refusals
            assert health_path.read_bytes() == health_before_refusals

        previous_health = None
        for _ in range(3):
            restarted_client = client()
            restarted = ProviderCircuit(restarted_client, health_path, clock=lambda: 1000.0)
            restarted_wal = ProviderDecisionWAL(wal_path)
            resumed = restarted.prepare_decision_lease(
                restarted_wal, STATE, QUESTIONS, identity=identity)
            assert resumed.binding() == lease.binding()
            try:
                if failure == "file_sync":
                    with pytest.raises(ProviderBlocked) as blocked:
                        await restarted.evaluate_async(
                            STATE, QUESTIONS, identity=identity, decision_lease=resumed)
                    assert blocked.value.called is True
                    assert blocked.value.delivery_phase == "may_have_been_sent"
                    assert resumed.inspect().state == "ambiguous"
                    assert restarted.state["category"] == "unknown_outcome"
                    assert restarted.state["phase"] == "exhausted"
                    assert restarted.state["attempts"] == 1
                else:
                    result = await restarted.evaluate_async(
                        STATE, QUESTIONS, identity=identity, decision_lease=resumed)
                    assert result.identity == identity
                    assert result.answers["ready"]["choice"] == "yes"
                    assert result.usage["input_tokens"] == 3
                    assert result.resolved_model == "resolved"
                    assert resumed.inspect().result_sha256 == record.result_sha256
                    assert restarted.state["attempts"] == 0
                    if failure == "none":
                        assert result == original
                assert restarted.state["in_flight"] is None
                current_health = health_path.read_bytes()
                if previous_health is not None:
                    assert current_health == previous_health
                previous_health = current_health
                assert len(calls) == 1
            finally:
                await restarted_client.aclose()

    asyncio.run(exercise())


def test_only_directory_sync_is_platform_restricted():
    parametrization = next(
        mark for mark in test_response_write_interruption_restarts_without_resending.pytestmark
        if mark.name == "parametrize"
    )
    file_sync, directory_sync, control = parametrization.args[1]
    assert file_sync == "file_sync"
    assert control == "none"
    assert directory_sync.values == ("directory_sync",)
    assert len(directory_sync.marks) == 1
    skip = directory_sync.marks[0]
    assert skip.name == "skipif"
    assert skip.args == (os.name != "posix",)
    assert skip.kwargs["reason"] == "Directory fsync requires POSIX"
