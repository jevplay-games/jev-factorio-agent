"""Offline coverage for draining multiple concurrent provider requests."""
import asyncio
import json

import httpx
import pytest

from jev_factorio.async_provider import (
    MAY_HAVE_BEEN_SENT,
    NOT_SENT,
    AsyncProviderClient,
    AsyncProviderClosed,
    AsyncProviderConnectionError,
    RequestIdentity,
    request_payload_sha256,
)
from jev_factorio.jev_client import AsyncJevClient


def identity(label):
    return RequestIdentity(*(f"{part}-{label}" for part in (
        "session", "actor", "observation", "decision", "request"
    )))


@pytest.mark.parametrize("owned", [True, False], ids=["owned", "borrowed"])
def test_close_drains_two_active_requests_and_rejects_waiters(owned):
    async def exercise():
        entered = {label: asyncio.Event() for label in ("success", "failure")}
        release = {label: asyncio.Event() for label in entered}
        bodies = []

        async def handler(request):
            body = json.loads(request.content)
            bodies.append(body)
            label = body["state"]["label"]
            assert label in entered
            entered[label].set()
            await release[label].wait()
            if label == "failure":
                raise httpx.ReadError("offline failure", request=request)
            return httpx.Response(200, request=request, json={
                "answers": {"answer": label},
                "usage": {"input_tokens": 7},
                "model": "resolved-success",
            })

        transport = httpx.MockTransport(handler)
        shared = None if owned else httpx.AsyncClient(transport=transport)
        options = {"transport": transport} if owned else {"http_client": shared}
        client = AsyncJevClient(
            api_key="offline", base_url="https://provider.invalid", model="requested",
            max_concurrency=2, max_queue=2, timeout=30, **options,
        )
        assert isinstance(client, AsyncProviderClient)
        tasks = []
        questions = {"question": "value"}
        ids = {label: identity(label) for label in (
            "success", "failure", "waiter-1", "waiter-2", "new"
        )}

        def start(label):
            task = asyncio.create_task(client.evaluate(
                {"label": label}, questions, identity=ids[label]
            ))
            tasks.append(task)
            return task

        async def until_waiters_queued():
            while client._waiting != 2:
                await asyncio.sleep(0)

        try:
            success, failure = start("success"), start("failure")
            await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered.values())), 3)
            waiters = [start("waiter-1"), start("waiter-2")]
            await asyncio.wait_for(until_waiters_queued(), 3)
            closing = asyncio.create_task(client.aclose())
            tasks.append(closing)

            for label, task in zip(("waiter-1", "waiter-2"), waiters):
                with pytest.raises(AsyncProviderClosed) as rejected:
                    await asyncio.wait_for(task, 3)
                assert rejected.value.identity == ids[label]
                assert rejected.value.delivery_phase == NOT_SENT
                assert rejected.value.may_have_been_sent is False
            with pytest.raises(AsyncProviderClosed) as rejected:
                await asyncio.wait_for(client.evaluate(
                    {"label": "new"}, questions, identity=ids["new"]
                ), 3)
            assert rejected.value.identity == ids["new"]
            assert rejected.value.delivery_phase == NOT_SENT
            assert rejected.value.may_have_been_sent is False
            assert not closing.done()
            assert not success.done() and not failure.done()
            assert not client.http_client.is_closed

            release["success"].set()
            result = await asyncio.wait_for(success, 3)
            assert result.identity == ids["success"]
            assert result.answers == {"answer": "success"}
            assert result.usage == {"input_tokens": 7}
            assert result.requested_model == "requested"
            assert result.resolved_model == "resolved-success"
            assert result.request_payload_sha256 == request_payload_sha256(
                client.prepare_decision_payload({"label": "success"}, questions)
            )
            assert not closing.done()
            assert not failure.done()
            assert not client.http_client.is_closed

            release["failure"].set()
            with pytest.raises(AsyncProviderConnectionError) as failed:
                await asyncio.wait_for(failure, 3)
            assert failed.value.identity == ids["failure"]
            assert failed.value.delivery_phase == MAY_HAVE_BEEN_SENT
            assert failed.value.may_have_been_sent is True
            await asyncio.wait_for(closing, 3)
            assert client.http_client.is_closed is owned
            await asyncio.wait_for(client.aclose(), 3)
            assert client.http_client.is_closed is owned
            assert {body["state"]["label"] for body in bodies} == {"success", "failure"}
            assert len(bodies) == 2
        finally:
            for event in release.values():
                event.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.wait_for(client.aclose(), 3)
            if shared is not None:
                await shared.aclose()

    asyncio.run(exercise())
