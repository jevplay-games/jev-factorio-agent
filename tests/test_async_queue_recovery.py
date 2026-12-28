"""Offline recovery of a saturated async provider queue after cancellations."""
import asyncio
import json

import httpx
import pytest

from jev_factorio.async_provider import (
    AsyncProviderCancelled,
    AsyncProviderQueueFull,
    RequestIdentity,
)
from jev_factorio.jev_client import AsyncJevClient


def test_cancelled_queue_entries_free_capacity_and_preserve_fifo():
    async def exercise():
        entered = []
        first_entered = asyncio.Event()
        final_entered = asyncio.Event()
        release_first = asyncio.Event()
        release_final = asyncio.Event()
        waiting = {name: asyncio.Event() for name in (
            "head", "survivor-1", "middle", "survivor-2", "replacement-1",
            "replacement-2", "close-1", "close-2",
        )}
        tasks = []

        async def handler(request):
            name = json.loads(request.content)["state"]["name"]
            entered.append(name)
            if name == "first":
                first_entered.set()
                await release_first.wait()
            elif name == "final":
                final_entered.set()
                await release_final.wait()
            return httpx.Response(200, json={"answers": {"name": name}}, request=request)

        client = AsyncJevClient(
            api_key="offline", base_url="https://provider.invalid",
            transport=httpx.MockTransport(handler), max_concurrency=1, max_queue=4,
            timeout=30,
        )
        original_wait = client._condition.wait

        async def observed_wait():
            task = asyncio.current_task()
            if task is not None and task.get_name() in waiting:
                waiting[task.get_name()].set()
            return await original_wait()

        client._condition.wait = observed_wait

        def identity(name):
            return RequestIdentity("session", "actor", "observation-" + name,
                                   "decision-" + name, "request-" + name)

        def start(name):
            task = asyncio.create_task(
                client.evaluate({"name": name}, {}, identity=identity(name)), name=name
            )
            tasks.append(task)
            return task

        async def wait(event):
            await asyncio.wait_for(event.wait(), timeout=2)

        async def reject_overflow(name):
            with pytest.raises(AsyncProviderQueueFull) as raised:
                await client.evaluate({"name": name}, {}, identity=identity(name))
            assert raised.value.identity == identity(name)
            assert raised.value.delivery_phase == "not_sent"
            assert not raised.value.may_have_been_sent

        try:
            first = start("first")
            await wait(first_entered)
            queued = {}
            for name in ("head", "survivor-1", "middle", "survivor-2"):
                queued[name] = start(name)
                await wait(waiting[name])
            await reject_overflow("overflow-before")
            assert entered == ["first"]

            for name in ("head", "middle"):
                queued[name].cancel()
                with pytest.raises(AsyncProviderCancelled) as raised:
                    await asyncio.wait_for(queued[name], timeout=2)
                assert raised.value.identity == identity(name)
                assert raised.value.delivery_phase == "not_sent"
                assert not raised.value.may_have_been_sent

            for name in ("replacement-1", "replacement-2"):
                queued[name] = start(name)
                await wait(waiting[name])
            await reject_overflow("overflow-after")
            assert entered == ["first"]

            release_first.set()
            expected = ["first", "survivor-1", "survivor-2", "replacement-1", "replacement-2"]
            results = await asyncio.wait_for(asyncio.gather(
                first, *(queued[name] for name in expected[1:])
            ), timeout=2)
            assert entered == expected
            for name, result in zip(expected, results):
                assert result.identity == identity(name)
                assert result.answers == {"name": name}

            final = start("final")
            await wait(final_entered)
            closers = [asyncio.create_task(client.aclose(), name=name)
                       for name in ("close-1", "close-2")]
            tasks.extend(closers)
            for name in ("close-1", "close-2"):
                await wait(waiting[name])
            assert not any(task.done() for task in closers)
            release_final.set()
            final_result = await asyncio.wait_for(final, timeout=2)
            assert final_result.identity == identity("final")
            assert final_result.answers == {"name": "final"}
            await asyncio.wait_for(asyncio.gather(*closers), timeout=2)
            assert client.http_client.is_closed
            assert entered == expected + ["final"]
            assert all(task.done() for task in tasks)
        finally:
            release_first.set()
            release_final.set()
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await client.aclose()

    asyncio.run(asyncio.wait_for(exercise(), timeout=10))
