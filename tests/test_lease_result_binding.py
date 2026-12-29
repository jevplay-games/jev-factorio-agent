"""Only the exact current WAL response may be replayed through a lease."""

import asyncio
from copy import deepcopy
from dataclasses import replace
import json
import shutil
from types import MappingProxyType
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest

from jev_factorio.async_provider import RequestIdentity
from jev_factorio.jev_client import AsyncJevClient
from jev_factorio.provider_decision_wal import (
    ProviderDecisionWAL,
    ProviderDecisionWALError,
    WALIdentityConflict,
    WALResponseConsumed,
)
from jev_factorio.provider_health import ProviderCircuit


QUESTIONS = {"ready": {"type": "choice", "criteria": {"yes": "ready", "no": "not ready"}}}


@pytest.fixture
def saved_responses(tmp_path):
    wal = ProviderDecisionWAL.initialize(tmp_path / "decisions.json")
    requests = []

    def reply(request):
        state = json.loads(request.content)["state"]
        requests.append(state)
        choice = "yes" if state["tick"] == 1 else "no"
        return httpx.Response(
            200,
            json={
                "answers": {
                    "ready": {
                        "type": "choice",
                        "choice": choice,
                        "probabilities": {"yes": float(choice == "yes"), "no": float(choice == "no")},
                        "confidence": 1.0,
                    },
                },
                "usage": {"details": {"input_tokens": 1}},
                "model": "test-resolved",
            },
        )

    def circuit(actor):
        client = AsyncJevClient(
            api_key="offline", model="test-model", transport=httpx.MockTransport(reply),
        )
        return ProviderCircuit(client, tmp_path / f"{actor}-health.json")

    async def save(actor, tick, identity=None):
        provider = circuit(actor)
        identity = identity or RequestIdentity(
            session_id="session", actor_id=actor, observation_id="observation",
            decision_id=f"decision-{actor}", request_id=str(uuid4()),
        )
        state = {"tick": tick}
        lease = provider.prepare_decision_lease(wal, state, QUESTIONS, identity=identity)
        try:
            result = await provider.evaluate_async(
                state, QUESTIONS, identity=identity, decision_lease=lease,
            )
        finally:
            await provider.client.aclose()
        return provider, lease, result

    return wal, requests, circuit, save


def _snapshot(wal, requests, *providers):
    def file_state(path):
        metadata = path.stat()
        return path.read_bytes(), metadata.st_ino, metadata.st_mtime_ns

    # WAL history determines the observation request budget. The health
    # sidecars and in-memory states also retain attempts and probe budgets.
    return (
        file_state(wal.path),
        deepcopy(requests),
        [(file_state(provider.path), deepcopy(provider.state)) for provider in providers],
    )


def test_subclass_identity_survives_evaluation_and_replay(saved_responses):
    class CallerIdentity(RequestIdentity):
        pass

    wal, requests, circuit, save = saved_responses
    identity = CallerIdentity("session", "first", "observation", "decision-first")
    provider, lease, result = asyncio.run(save("first", 1, identity))
    assert result.identity is identity
    assert requests == [{"tick": 1}]
    before = _snapshot(wal, requests, provider)

    async def replay():
        reopened = circuit("first")
        try:
            return await reopened.evaluate_async(
                {"tick": 1}, QUESTIONS, identity=identity, decision_lease=lease,
            )
        finally:
            await reopened.client.aclose()

    replayed = asyncio.run(replay())
    assert replayed.identity is identity
    assert replayed == result
    assert _snapshot(wal, requests, provider) == before

    consumed = wal.consume_response(lease.identity, lease.wal_request, lease.inspect().result_sha256)
    assert lease.validate_consumed_response(consumed, expected_model=lease.model_id,
        expected_payload_sha256=lease.request_payload_sha256, questions=QUESTIONS) is None


@pytest.mark.parametrize("field", [
    "session_id", "actor_id", "observation_id", "decision_id", "request_id",
])
def test_subclass_equality_cannot_hide_changed_identity_fields(saved_responses, field):
    class PermissiveIdentity(RequestIdentity):
        def __eq__(self, other):
            return isinstance(other, RequestIdentity)

    _, _, _, save = saved_responses
    _, lease, _ = asyncio.run(save("first", 1))
    changed = replace(lease.request_identity, **{field: str(uuid4())})
    identity = PermissiveIdentity(
        changed.session_id, changed.actor_id, changed.observation_id,
        changed.decision_id, changed.request_id,
    )
    with pytest.raises(ValueError, match="durable WAL request binding"):
        replace(lease, request_identity=identity).recover_result()


@pytest.mark.parametrize("consumed", [False, True], ids=["replay", "consumed"])
@pytest.mark.parametrize("field", [
    "session_id", "actor_id", "observation_id", "decision_id", "request_id",
    "request_sha256", "request_payload_sha256", "wal_id",
])
def test_string_subclass_cannot_hide_changed_binding(saved_responses, field, consumed):
    class PermissiveString(str):
        def __eq__(self, other):
            return True

        def __ne__(self, other):
            return False

    wal, requests, _, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    if field in {"request_sha256", "request_payload_sha256", "wal_id"}:
        changed = replace(lease, **{field: PermissiveString("0" * 64)})
    else:
        identity = replace(lease.request_identity, **{field: PermissiveString(str(uuid4()))})
        changed = replace(lease, request_identity=identity)

    if consumed:
        receipt = wal.consume_response(lease.identity, lease.wal_request, lease.inspect().result_sha256)
    before = _snapshot(wal, requests, provider)
    with pytest.raises(ValueError, match="durable WAL request binding"):
        if consumed:
            changed.validate_consumed_response(
                receipt, expected_model=lease.model_id,
                expected_payload_sha256=lease.request_payload_sha256,
            )
        else:
            changed.recover_result()
    assert _snapshot(wal, requests, provider) == before


def test_saved_responses_cannot_be_swapped_between_same_model_leases(saved_responses):
    wal, requests, _, save = saved_responses
    first, first_lease, _ = asyncio.run(save("first", 1))
    second, second_lease, _ = asyncio.run(save("second", 2))
    first_record = first_lease.inspect()
    second_record = second_lease.inspect()
    assert first_lease.model_id == second_lease.model_id
    assert first_record.result != second_record.result
    before = _snapshot(wal, requests, first, second)

    for lease, wrong_record in ((first_lease, second_record), (second_lease, first_record)):
        with pytest.raises((ValueError, ProviderDecisionWALError)):
            lease.recover_result(wrong_record)
        assert _snapshot(wal, requests, first, second) == before


@pytest.mark.parametrize("change", ["wal", "wal_id"])
@pytest.mark.parametrize("mode", ["implicit", "supplied", "consumed", "circuit", "acknowledge"])
def test_mismatched_wal_is_rejected_before_read(saved_responses, tmp_path, change, mode):
    wal, requests, circuit, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    if change == "wal":
        copied = ProviderDecisionWAL(tmp_path / "copy.json")
        shutil.copy(wal.path, copied.path)
        changed = replace(lease, wal=copied)
    else:
        changed = replace(lease, wal_id="0" * 64)

    if mode in {"consumed", "acknowledge"}:
        # Consumption on a copy must not count as consumption on the original.
        receipt = changed.wal.consume_response(
            lease.identity, lease.wal_request, receipt.result_sha256,
        )
    elif change == "wal":
        # The copy still has a replayable answer after the original was consumed.
        wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)

    reopened = circuit("first")
    before = _snapshot(wal, requests, provider, reopened)
    ledger_before = changed.wal.path.read_bytes()

    async def recover():
        try:
            if mode == "circuit":
                await reopened.evaluate_async(
                    {"tick": 1}, QUESTIONS, identity=lease.request_identity, decision_lease=changed,
                )
            elif mode == "acknowledge":
                reopened.acknowledge_decision_consumed(changed)
            elif mode == "consumed":
                changed.validate_consumed_response(
                    receipt, expected_model=lease.model_id,
                    expected_payload_sha256=lease.request_payload_sha256,
                )
            else:
                changed.recover_result(receipt if mode == "supplied" else None)
        finally:
            await reopened.client.aclose()

    with patch.object(changed.wal, "inspect", wraps=changed.wal.inspect) as inspect:
        with pytest.raises(ValueError, match="durable WAL request binding"):
            asyncio.run(recover())
        inspect.assert_not_called()
    assert changed.wal.path.read_bytes() == ledger_before
    assert _snapshot(wal, requests, provider, reopened) == before


def test_saved_response_cannot_be_replayed_for_a_changed_request(saved_responses):
    wal, requests, _, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    record = lease.inspect()
    changed_lease = provider.prepare_decision_lease(
        wal, {"tick": 2}, QUESTIONS, identity=lease.request_identity,
    )
    assert changed_lease.identity == lease.identity
    assert changed_lease.request_sha256 != lease.request_sha256
    before = _snapshot(wal, requests, provider)

    for supplied in (None, record):
        with pytest.raises(WALIdentityConflict):
            changed_lease.recover_result(supplied)
        assert _snapshot(wal, requests, provider) == before


@pytest.mark.parametrize("supplied_view", ["omitted", "stale", "relabeled"])
def test_saved_response_is_refused_after_consumption(saved_responses, supplied_view):
    wal, requests, _, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    record = lease.inspect()
    consumed = wal.consume_response(lease.identity, lease.wal_request, record.result_sha256)
    assert consumed.state == "consumed"
    before = _snapshot(wal, requests, provider)
    supplied = {
        "omitted": None,
        "stale": record,
        "relabeled": replace(consumed, state="response_received"),
    }[supplied_view]

    with pytest.raises(WALResponseConsumed):
        lease.recover_result(supplied)
    assert _snapshot(wal, requests, provider) == before


@pytest.mark.parametrize("change", ["answer", "usage", "usage_type", "request_digest", "result_digest"])
def test_altered_saved_record_is_refused(saved_responses, change):
    wal, requests, _, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    record = lease.inspect()
    if change == "answer":
        answer = MappingProxyType({**record.result["answers"]["ready"], "confidence": 0.5})
        answers = MappingProxyType({"ready": answer})
        changed_record = replace(record, result=MappingProxyType({**record.result, "answers": answers}))
    elif change in {"usage", "usage_type"}:
        # bool and int compare equal in Python despite being distinct JSON.
        tokens = True if change == "usage_type" else 2
        usage = MappingProxyType({"details": MappingProxyType({"input_tokens": tokens})})
        changed_record = replace(record, result=MappingProxyType({**record.result, "usage": usage}))
    else:
        field = "request_sha256" if change == "request_digest" else "result_sha256"
        changed_record = replace(record, **{field: "0" * 64})
    before = _snapshot(wal, requests, provider)

    with pytest.raises((ValueError, ProviderDecisionWALError)):
        lease.recover_result(changed_record)
    assert _snapshot(wal, requests, provider) == before


def test_exact_response_replays_with_and_without_record_before_and_after_reopen(saved_responses):
    wal, requests, circuit, save = saved_responses
    provider, lease, result = asyncio.run(save("first", 1))
    record = lease.inspect()
    before = _snapshot(wal, requests, provider)

    assert lease.recover_result() == result
    assert lease.recover_result(record) == result
    assert _snapshot(wal, requests, provider) == before

    reopened_wal = ProviderDecisionWAL(wal.path)
    reopened_provider = circuit("first")
    reopened_lease = reopened_provider.prepare_decision_lease(
        reopened_wal, {"tick": 1}, QUESTIONS, identity=result.identity,
    )
    assert reopened_lease.recover_result() == result
    assert reopened_lease.recover_result(record) == result
    assert reopened_lease.recover_result(reopened_lease.inspect()) == result
    assert _snapshot(reopened_wal, requests, reopened_provider) == before

@pytest.mark.parametrize("change", ["stale", "relabeled", "nested", "request", "missing"])
def test_consumed_receipt_validation_requires_exact_current_binding(saved_responses, change):
    wal, requests, _, save = saved_responses
    provider, lease, result = asyncio.run(save("first", 1))
    response = lease.inspect()
    consumed = wal.consume_response(lease.identity, lease.wal_request, response.result_sha256)
    before = _snapshot(wal, requests, provider)
    assert lease.validate_consumed_response(consumed, expected_model=lease.model_id,
        expected_payload_sha256=lease.request_payload_sha256, questions=QUESTIONS) is None
    if change == "stale":
        supplied = response
    elif change == "relabeled":
        supplied = replace(consumed, state="response_received")
    elif change == "nested":
        usage = MappingProxyType({"details": MappingProxyType({"input_tokens": True})})
        supplied = replace(consumed, result=MappingProxyType({**consumed.result, "usage": usage}))
    elif change == "request":
        supplied = consumed
        lease = provider.prepare_decision_lease(
            wal, {"tick": 2}, QUESTIONS, identity=lease.request_identity)
    else:
        supplied = None
    with pytest.raises((ValueError, ProviderDecisionWALError)):
        lease.validate_consumed_response(supplied, expected_model=lease.model_id,
            expected_payload_sha256=lease.request_payload_sha256, questions=QUESTIONS)
    assert _snapshot(wal, requests, provider) == before


def test_consumed_validation_cannot_export_result(saved_responses):
    wal, _, _, save = saved_responses
    _, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    consumed = wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)
    captured = []
    with pytest.raises(TypeError):
        lease.validate_consumed_response(consumed, captured.append)
    assert captured == []
    assert lease.validate_consumed_response(consumed, expected_model=lease.model_id,
        expected_payload_sha256=lease.request_payload_sha256, questions=QUESTIONS) is None
    with pytest.raises(WALResponseConsumed):
        lease.recover_result(consumed)

    class CaptureComparison:
        def __eq__(self, other):
            captured.append(other)
            return True

    with pytest.raises(ValueError, match="validation parameters"):
        lease.validate_consumed_response(consumed, expected_model=CaptureComparison(),
            expected_payload_sha256=lease.request_payload_sha256)
    assert captured == []


@pytest.mark.parametrize("change", ["model", "payload", "questions"])
def test_consumed_validation_checks_archived_requirements(saved_responses, change):
    wal, _, _, save = saved_responses
    _, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    consumed = wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)
    model = "wrong" if change == "model" else lease.model_id
    payload = "0" * 64 if change == "payload" else lease.request_payload_sha256
    questions = {"other": QUESTIONS["ready"]} if change == "questions" else QUESTIONS
    with pytest.raises(ValueError):
        lease.validate_consumed_response(consumed, expected_model=model,
            expected_payload_sha256=payload, questions=questions)

@pytest.mark.parametrize("consumed", [False, True], ids=["replay", "consumed"])
@pytest.mark.parametrize("field", ["state", "phase", "request_sha256", "result_sha256",
    "error_category", "event_count", "http_status", "failure_at", "identity"])
def test_receipt_metadata_rejects_deceptive_equality(saved_responses, field, consumed):
    class Deceptive:
        def __eq__(self, other):
            return True

    class DeceptiveString(str):
        def __eq__(self, other):
            return True

    wal, requests, _, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    if consumed:
        receipt = wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)
    value = (DeceptiveString("forged") if field in {
        "state", "phase", "request_sha256", "result_sha256"} else Deceptive())
    changed = replace(receipt, **{field: value})
    before = _snapshot(wal, requests, provider)
    with pytest.raises(ValueError):
        if consumed:
            lease.validate_consumed_response(changed, expected_model=lease.model_id,
                expected_payload_sha256=lease.request_payload_sha256)
        else:
            lease.recover_result(changed)
    assert _snapshot(wal, requests, provider) == before


@pytest.mark.parametrize("consumed", [False, True], ids=["replay", "consumed"])
@pytest.mark.parametrize("location", ["result", "nested", "cooldown"])
def test_receipt_comparison_never_passes_saved_data_to_caller(saved_responses, consumed, location):
    captured = []

    class Capture:
        def __eq__(self, other):
            captured.append(other)
            return True

    wal, _, _, save = saved_responses
    _, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    if consumed:
        receipt = wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)
    if location == "result":
        changed = replace(receipt, result=Capture())
    elif location == "nested":
        changed = replace(receipt, result=MappingProxyType({**receipt.result, "answers": Capture()}))
    else:
        changed = replace(receipt, cooldown=Capture())
    with pytest.raises(ValueError):
        if consumed:
            lease.validate_consumed_response(changed, expected_model=lease.model_id,
                expected_payload_sha256=lease.request_payload_sha256)
        else:
            lease.recover_result(changed)
    assert captured == []

@pytest.mark.parametrize("consumed", [False, True], ids=["replay", "consumed"])
@pytest.mark.parametrize("field", ["session_id", "actor_id", "observation_id", "decision_id",
    "request_id", "provider_id", "model_id"])
def test_receipt_identity_rejects_deceptive_string(saved_responses, field, consumed):
    class DeceptiveString(str):
        def __eq__(self, other):
            return True
        def __ne__(self, other):
            return False

    wal, _, _, save = saved_responses
    _, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    if consumed:
        receipt = wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)
    forged_identity = replace(receipt.identity)
    object.__setattr__(forged_identity, field, DeceptiveString("forged"))
    forged = replace(receipt, identity=forged_identity)
    with pytest.raises(ValueError):
        if consumed:
            lease.validate_consumed_response(forged, expected_model=lease.model_id,
                expected_payload_sha256=lease.request_payload_sha256)
        else:
            lease.recover_result(forged)


@pytest.mark.parametrize("mode", ["implicit", "supplied", "consumed"])
def test_changed_request_json_alone_invalidates_receipt(saved_responses, mode):
    wal, requests, _, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    payload = lease.payload
    payload["state"]["tick"] = 2
    changed = replace(lease, request_json=json.dumps(payload))
    if mode == "consumed":
        receipt = wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)

    before = _snapshot(wal, requests, provider)
    with pytest.raises(ValueError, match="durable WAL request binding"):
        if mode == "consumed":
            changed.validate_consumed_response(
                receipt, expected_model=lease.model_id,
                expected_payload_sha256=lease.request_payload_sha256,
            )
        else:
            changed.recover_result(receipt if mode == "supplied" else None)
    assert _snapshot(wal, requests, provider) == before


def test_response_consumed_during_receipt_enumeration_cannot_replay(saved_responses):
    wal, requests, _, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    snapshots = []

    class ConsumingMapping(dict):
        def items(self):
            wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)
            snapshots.append(_snapshot(wal, requests, provider))
            return super().items()

    supplied = replace(receipt, result=MappingProxyType(ConsumingMapping(receipt.result)))
    with pytest.raises(WALResponseConsumed):
        lease.recover_result(supplied)
    assert snapshots == [_snapshot(wal, requests, provider)]


def test_response_consumed_by_identity_field_access_cannot_replay(saved_responses):
    wal, _, _, save = saved_responses
    _, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()

    class ConsumingIdentity(RequestIdentity):
        armed = False

        def __getattribute__(self, name):
            if name == "request_id" and self.armed:
                wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)
            return super().__getattribute__(name)

    identity = lease.request_identity
    caller = ConsumingIdentity(identity.session_id, identity.actor_id, identity.observation_id,
                               identity.decision_id, identity.request_id)
    ConsumingIdentity.armed = True
    with pytest.raises(WALResponseConsumed):
        replace(lease, request_identity=caller).recover_result()


@pytest.mark.parametrize("mode", ["implicit", "supplied", "consumed"])
@pytest.mark.parametrize("field", ["provider_id", "model_id", "health_state_sha256", "trace_binding"])
def test_lease_configuration_must_match_wal(saved_responses, mode, field):
    wal, requests, _, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    receipt = lease.inspect()
    if mode == "consumed":
        receipt = wal.consume_response(lease.identity, lease.wal_request, receipt.result_sha256)
    if field == "provider_id":
        other = AsyncJevClient(api_key="offline", model=lease.model_id,
                               base_url="https://other.example.invalid")
        value = other.decision_provider_id()
        asyncio.run(other.aclose())
    else:
        value = {"model_id": "other-model", "health_state_sha256": "0" * 64,
                 "trace_binding": {"session_id": "other"}}[field]
    changed = replace(lease, **{field: value})
    if field == "provider_id":
        other = AsyncJevClient(api_key="offline", model=lease.model_id,
                               base_url="https://other.example.invalid")
        changed.assert_call(other, {"tick": 1}, QUESTIONS, lease.request_identity)
        asyncio.run(other.aclose())
    before = _snapshot(wal, requests, provider)
    with pytest.raises(ValueError, match="durable WAL request binding"):
        if mode == "consumed":
            changed.validate_consumed_response(receipt, expected_model=lease.model_id,
                                               expected_payload_sha256=lease.request_payload_sha256)
        else:
            changed.recover_result(receipt if mode == "supplied" else None)
    assert _snapshot(wal, requests, provider) == before


def test_reopened_circuit_rejects_another_endpoint(saved_responses):
    wal, requests, circuit, save = saved_responses
    provider, lease, _ = asyncio.run(save("first", 1))
    reopened = circuit("first")
    client = reopened.client
    client.base_url = "https://other.example.invalid"
    changed = replace(lease, provider_id=client.decision_provider_id())
    before = _snapshot(wal, requests, provider, reopened)

    async def replay():
        try:
            await reopened.evaluate_async({"tick": 1}, QUESTIONS,
                                          identity=lease.request_identity, decision_lease=changed)
        finally:
            await client.aclose()

    with pytest.raises(ValueError, match="durable WAL request binding"):
        asyncio.run(replay())
    assert _snapshot(wal, requests, provider, reopened) == before
