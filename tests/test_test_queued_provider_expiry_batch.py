"""A burst of queued deadlines releases capacity without disturbing FIFO."""

import asyncio
import json
import time

import httpx
import pytest

from jev_factorio.async_provider import (
    AsyncProviderClient,
    AsyncProviderDeadlineExceeded,
    RequestIdentity,
)


def test_expiry_batch_reuses_queue_positions_and_preserves_survivor_ownership():
    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()
        sent = []
        admitted = {}
        tasks = {}
        identities = {}

        async def handler(request):
            label = json.loads(request.content)["label"]
            sent.append(label)
            if label == "active":
                entered.set()
                await release.wait()
            return httpx.Response(200, json={"owner": label}, request=request)

        client = AsyncProviderClient(
            transport=httpx.MockTransport(handler), max_concurrency=1,
            max_queue=6, timeout=60,
        )
        original_wait = client._condition.wait

        async def observe_wait():
            name = asyncio.current_task().get_name()
            if name in admitted:
                admitted[name].set()
            return await original_wait()

        client._condition.wait = observe_wait

        def start(label, *, short=False):
            identity = RequestIdentity(
                session_id="session-" + label, actor_id="actor-" + label,
                observation_id="observation-" + label, decision_id="decision-" + label,
                request_id="request-" + label,
            )
            identities[label] = identity
            admitted[label] = asyncio.Event()
            tasks[label] = asyncio.create_task(
                client.post_json(
                    identity=identity, url="https://offline.invalid", headers={},
                    payload={"label": label},
                    deadline=time.monotonic() + (3 if short else 60),
                ), name=label,
            )

        async def enqueue(label, *, short=False):
            start(label, short=short)
            await asyncio.wait_for(admitted[label].wait(), 5)
            assert not tasks[label].done()

        try:
            start("active")
            await asyncio.wait_for(entered.wait(), 5)
            for label in ("expired-1", "old-1", "expired-2", "old-2",
                          "expired-3", "old-3"):
                await enqueue(label, short=label.startswith("expired"))
            assert client._waiting == 6

            for label in ("expired-1", "expired-2", "expired-3"):
                with pytest.raises(AsyncProviderDeadlineExceeded) as failure:
                    await asyncio.wait_for(tasks[label], 10)
                assert failure.value.identity == identities[label]
                assert failure.value.delivery_phase == "not_sent"
                assert failure.value.may_have_been_sent is False
            assert not tasks["active"].done()
            assert sent == ["active"]
            assert client._waiting == 3

            for label in ("new-1", "new-2", "new-3"):
                await enqueue(label)
            assert client._waiting == 6
            assert sent == ["active"]
            release.set()

            expected = ["active", "old-1", "old-2", "old-3",
                        "new-1", "new-2", "new-3"]
            for label in expected:
                body, digest = await asyncio.wait_for(tasks[label], 10)
                assert body == {"owner": label}
                assert isinstance(digest, str) and len(digest) == 64
            assert sent == expected
            assert len(sent) == len(set(sent))
            assert client._active == client._waiting == 0
        finally:
            release.set()
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            await asyncio.wait_for(client.aclose(), 10)
        assert client.http_client.is_closed

    asyncio.run(exercise())
