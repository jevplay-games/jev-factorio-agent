"""Cancellation frees one FIFO queue place without sending the waiter."""

import asyncio
import json

import httpx
import pytest

from jev_factorio.async_provider import (
    NOT_SENT,
    AsyncProviderCancelled,
    AsyncProviderClient,
    AsyncProviderQueueFull,
    RequestIdentity,
)


def test_middle_waiter_cancellation_preserves_fifo_and_capacity():
    async def exercise():
        baseline_tasks = set(asyncio.all_tasks())
        first_entered = asyncio.Event()
        release_first = asyncio.Event()
        queued = {name: asyncio.Event() for name in ("second", "middle", "fourth", "replacement")}
        sent = []

        async def handler(request):
            assert request.method == "POST"
            label = json.loads(request.content)["label"]
            sent.append(label)
            if label == "first":
                first_entered.set()
                await release_first.wait()
            return httpx.Response(200, json={"label": label}, request=request)

        client = AsyncProviderClient(
            transport=httpx.MockTransport(handler), max_concurrency=1, max_queue=3,
            timeout=60,
        )
        original_wait = client._condition.wait

        async def observe_wait():
            task = asyncio.current_task()
            if task is not None and task.get_name() in queued:
                queued[task.get_name()].set()
            return await original_wait()

        client._condition.wait = observe_wait
        identities = {
            name: RequestIdentity("session", "actor", "observation", name, name)
            for name in ("first", "second", "middle", "fourth", "replacement", "overflow")
        }
        tasks = {}

        def start(name):
            tasks[name] = asyncio.create_task(client.post_json(
                identity=identities[name], url="https://provider.invalid", headers={},
                payload={"label": name},
            ), name=name)
            return tasks[name]

        async def reject_overflow():
            with pytest.raises(AsyncProviderQueueFull) as error:
                await client.post_json(
                    identity=identities["overflow"], url="https://provider.invalid",
                    headers={}, payload={"label": "overflow"},
                )
            assert error.value.identity is identities["overflow"]
            assert error.value.delivery_phase == NOT_SENT
            assert not error.value.may_have_been_sent

        try:
            start("first")
            await asyncio.wait_for(first_entered.wait(), 5)
            for name in ("second", "middle", "fourth"):
                start(name)
                await asyncio.wait_for(queued[name].wait(), 5)
            assert client._active == 1
            assert client._waiting == 3
            await reject_overflow()

            tasks["middle"].cancel()
            with pytest.raises(AsyncProviderCancelled) as error:
                await asyncio.wait_for(tasks["middle"], 5)
            assert error.value.identity is identities["middle"]
            assert error.value.delivery_phase == NOT_SENT
            assert not error.value.may_have_been_sent
            assert not tasks["middle"].cancelled()
            assert client._active == 1
            assert client._waiting == 2
            assert sent == ["first"]

            start("replacement")
            await asyncio.wait_for(queued["replacement"].wait(), 5)
            assert client._waiting == 3
            await reject_overflow()
            assert sent == ["first"]
            assert all(not tasks[name].done() for name in ("first", "second", "fourth", "replacement"))

            release_first.set()
            names = ("first", "second", "fourth", "replacement")
            results = await asyncio.wait_for(asyncio.gather(*(tasks[name] for name in names)), 5)
            assert [body for body, _ in results] == [{"label": name} for name in names]
            assert sent == list(names)
            assert client._active == 0
            assert client._waiting == 0
            assert not client._waiters
        finally:
            release_first.set()
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.wait_for(asyncio.gather(*tasks.values(), return_exceptions=True), 5)
            await asyncio.wait_for(client.aclose(), 5)
        assert client.http_client.is_closed
        assert not [task for task in asyncio.all_tasks() if task not in baseline_tasks and not task.done()]

    asyncio.run(exercise())
