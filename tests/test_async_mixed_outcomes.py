"""Mixed outcomes for independent requests sharing a bounded provider client."""
from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter

import httpx
import pytest

from jev_factorio.async_provider import (
    AsyncProviderCancelled,
    AsyncProviderHTTPError,
    RequestIdentity,
)
from jev_factorio.jev_client import AsyncJevClient


QUESTIONS = {"result": {"type": "choice", "criteria": {"yes": "ready"}}}


def identity(label):
    return RequestIdentity(
        session_id="session-" + label, actor_id="actor-" + label,
        observation_id="observation-" + label, decision_id="decision-" + label,
        request_id="request-" + label,
    )


def payload_digest(payload):
    canonical = json.dumps(payload, ensure_ascii=False, allow_nan=False,
                           sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(canonical).hexdigest()


@pytest.mark.parametrize("failure", ["cancel", "http"])
def test_mixed_outcomes_preserve_independent_requests_and_release_both_slots(failure):
    async def exercise():
        labels = ("failure", "success", "reuse-one", "reuse-two")
        entered = {label: asyncio.Event() for label in labels}
        release = {label: asyncio.Event() for label in labels}
        sent = []

        async def handler(request):
            payload = json.loads(request.content)
            label = payload["state"]["label"]
            sent.append(payload)
            entered[label].set()
            await release[label].wait()
            if label == "failure" and failure == "http":
                return httpx.Response(503, request=request)
            return httpx.Response(200, request=request, json={
                "answers": {"result": {"type": "choice", "choice": label}},
                "usage": {"input_tokens": {"success": 17, "reuse-one": 23,
                                             "reuse-two": 31}.get(label, 7)},
                "model": "resolved-" + label,
            })

        client = AsyncJevClient(
            api_key="offline", model="requested-model", max_concurrency=2,
            max_queue=0, transport=httpx.MockTransport(handler),
        )
        tasks = []

        def start(label):
            task = asyncio.create_task(client.evaluate(
                {"label": label}, QUESTIONS, identity=identity(label)))
            tasks.append(task)
            return task

        def assert_result(result, label, tokens):
            assert result.identity == identity(label)
            assert result.answers == {"result": {"type": "choice", "choice": label}}
            assert result.usage == {"input_tokens": tokens}
            assert result.requested_model == "requested-model"
            assert result.resolved_model == "resolved-" + label
            assert result.request_payload_sha256 == payload_digest({
                "state": {"label": label}, "questions": QUESTIONS,
                "model": "requested-model",
            })

        try:
            failed = start("failure")
            successful = start("success")
            await asyncio.wait_for(asyncio.gather(
                entered["failure"].wait(), entered["success"].wait()), 2)
            if failure == "cancel":
                failed.cancel()
                expected_error = AsyncProviderCancelled
                phase = "may_have_been_sent"
            else:
                release["failure"].set()
                expected_error = AsyncProviderHTTPError
                phase = "response_received"
            with pytest.raises(expected_error) as caught:
                await asyncio.wait_for(failed, 2)
            assert caught.value.identity == identity("failure")
            assert caught.value.delivery_phase == phase
            assert caught.value.may_have_been_sent
            if failure == "http":
                assert caught.value.response.status_code == 503
            assert not successful.done()
            release["success"].set()
            assert_result(await asyncio.wait_for(successful, 2), "success", 17)

            # Hold two fresh calls together to prove both permits were returned.
            first = start("reuse-one")
            second = start("reuse-two")
            await asyncio.wait_for(asyncio.gather(
                entered["reuse-one"].wait(), entered["reuse-two"].wait()), 2)
            release["reuse-one"].set()
            release["reuse-two"].set()
            assert_result(await asyncio.wait_for(first, 2), "reuse-one", 23)
            assert_result(await asyncio.wait_for(second, 2), "reuse-two", 31)
            assert Counter(p["state"]["label"] for p in sent) == Counter(labels)
        finally:
            for event in release.values():
                event.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.wait_for(client.aclose(), 2)
        assert client.http_client.is_closed
        assert client._active == 0
        assert client._waiting == 0
        assert not [task for task in asyncio.all_tasks()
                    if task is not asyncio.current_task() and not task.done()]

    asyncio.run(exercise())
