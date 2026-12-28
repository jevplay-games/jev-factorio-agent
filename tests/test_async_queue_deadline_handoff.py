"""An expired queue head must hand its place to the next eligible request."""
import asyncio
import json
import time

import httpx
import pytest

from jev_factorio.async_provider import AsyncProviderDeadlineExceeded, RequestIdentity
from jev_factorio.jev_client import AsyncJevClient


QUESTIONS = {"ready": {"type": "choice", "criteria": {"yes": "ready"}}}


def identity(label):
    return RequestIdentity(
        session_id="session-" + label,
        actor_id="actor-" + label,
        observation_id="observation-" + label,
        decision_id="decision-" + label,
        request_id="request-" + label,
    )


def test_expired_head_frees_queue_space_without_overtaking_survivor():
    async def exercise():
        first_entered = asyncio.Event()
        release_first = asyncio.Event()
        survivor_entered = asyncio.Event()
        release_survivor = asyncio.Event()
        posted = []
        active_count = 0
        peak_active = 0

        async def handler(request):
            nonlocal active_count, peak_active
            payload = json.loads(request.content)
            label = payload["state"]["label"]
            posted.append(payload)
            active_count += 1
            peak_active = max(peak_active, active_count)
            try:
                if label == "active":
                    first_entered.set()
                    await release_first.wait()
                elif label == "survivor":
                    survivor_entered.set()
                    await release_survivor.wait()
                return httpx.Response(200, json={"answers": {"label": label}}, request=request)
            finally:
                active_count -= 1

        client = AsyncJevClient(
            api_key="offline", transport=httpx.MockTransport(handler),
            max_concurrency=1, max_queue=2, timeout=30,
        )
        tasks = []

        def start(label, deadline):
            task = asyncio.create_task(client.evaluate(
                {"label": label}, QUESTIONS, identity=identity(label), deadline=deadline,
            ))
            tasks.append(task)
            return task

        async def wait_for_waiters(count):
            async def poll():
                while client._waiting != count:
                    await asyncio.sleep(0)
            await asyncio.wait_for(poll(), timeout=3)

        try:
            active = start("active", time.monotonic() + 30)
            await asyncio.wait_for(first_entered.wait(), timeout=3)
            expired = start("expired", time.monotonic() + 1)
            await wait_for_waiters(1)
            survivor = start("survivor", time.monotonic() + 30)
            await wait_for_waiters(2)

            with pytest.raises(AsyncProviderDeadlineExceeded) as failure:
                await asyncio.wait_for(expired, timeout=3)
            assert failure.value.identity == identity("expired")
            assert failure.value.delivery_phase == "not_sent"
            assert failure.value.may_have_been_sent is False
            assert not active.done() and not survivor.done()
            assert client._waiting == 1
            assert [payload["state"]["label"] for payload in posted] == ["active"]

            replacement = start("replacement", time.monotonic() + 30)
            await wait_for_waiters(2)
            assert not replacement.done()
            release_first.set()
            await asyncio.wait_for(survivor_entered.wait(), timeout=3)
            assert not replacement.done()
            assert [payload["state"]["label"] for payload in posted] == ["active", "survivor"]
            release_survivor.set()
            results = await asyncio.wait_for(asyncio.gather(active, survivor, replacement), timeout=3)
            for label, result in zip(("active", "survivor", "replacement"), results):
                assert result.identity == identity(label)
                assert result.answers == {"label": label}
            assert posted == [
                {"state": {"label": label}, "model": client.model, "questions": QUESTIONS}
                for label in ("active", "survivor", "replacement")
            ]
            assert peak_active == 1
            assert active_count == 0
        finally:
            release_first.set()
            release_survivor.set()
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=3)
            await asyncio.wait_for(client.aclose(), timeout=3)
        assert client.http_client.is_closed
        assert client._active == client._waiting == 0

    asyncio.run(exercise())
