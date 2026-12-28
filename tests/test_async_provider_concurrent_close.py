"""Concurrent shutdown with owned and borrowed HTTP clients, entirely offline."""
import asyncio

import httpx
import pytest

from jev_factorio.async_provider import AsyncProviderClosed, RequestIdentity
from jev_factorio.jev_client import AsyncJevClient


def identity(label):
    return RequestIdentity("session", "actor", "observation", label, label)


class CountingTransport(httpx.MockTransport):
    def __init__(self):
        self.request_entered = asyncio.Event()
        self.release_response = asyncio.Event()
        self.close_entered = asyncio.Event()
        self.release_close = asyncio.Event()
        self.requests = 0
        self.closes = 0
        super().__init__(self.handle)

    async def handle(self, request):
        self.requests += 1
        if self.requests == 1:
            self.request_entered.set()
            await self.release_response.wait()
        return httpx.Response(200, json={"answers": {"ok": True}}, request=request)

    async def aclose(self):
        self.closes += 1
        self.close_entered.set()
        await self.release_close.wait()
        await super().aclose()


class ObservedCloseLock(asyncio.Lock):
    def __init__(self, pause_first):
        super().__init__()
        self.pause_first = pause_first
        self.first_entered = asyncio.Event()
        self.second_attempted = asyncio.Event()
        self.release_first = asyncio.Event()
        self.attempts = 0

    async def __aenter__(self):
        self.attempts += 1
        if self.attempts == 2:
            self.second_attempted.set()
        await self.acquire()
        if self.attempts == 1:
            self.first_entered.set()
            if self.pause_first:
                try:
                    await self.release_first.wait()
                except BaseException:
                    self.release()
                    raise
        return self


@pytest.mark.parametrize("borrowed", [False, True], ids=["owned", "borrowed"])
def test_concurrent_close_cancellation_drains_and_preserves_ownership(borrowed):
    async def exercise():
        transport = CountingTransport()
        shared = httpx.AsyncClient(transport=transport) if borrowed else None
        options = {"http_client": shared} if borrowed else {"transport": transport}
        client = AsyncJevClient(api_key="offline", max_concurrency=1, max_queue=2,
                                timeout=10, **options)
        lock = ObservedCloseLock(pause_first=borrowed)
        client._close_lock = lock
        active_id = identity("active")
        queued_ids = [identity("queued-1"), identity("queued-2")]
        active = asyncio.create_task(client.evaluate({}, {}, identity=active_id))
        await transport.request_entered.wait()
        queued = [asyncio.create_task(client.evaluate({}, {}, identity=item))
                  for item in queued_ids]
        while client._waiting != len(queued):
            await asyncio.sleep(0)

        first = asyncio.create_task(client.aclose())
        for task, item in zip(queued, queued_ids):
            with pytest.raises(AsyncProviderClosed) as rejected:
                await task
            assert rejected.value.identity is item
            assert rejected.value.delivery_phase == "not_sent"
            assert not rejected.value.may_have_been_sent
        assert not active.done()
        assert not first.done()

        rejected_id = identity("new")
        with pytest.raises(AsyncProviderClosed) as rejected:
            await client.evaluate({}, {}, identity=rejected_id)
        assert rejected.value.identity is rejected_id
        assert rejected.value.delivery_phase == "not_sent"
        assert transport.requests == 1

        transport.release_response.set()
        result = await active
        assert result.identity is active_id
        assert result.answers == {"ok": True}
        await lock.first_entered.wait()
        if not borrowed:
            await transport.close_entered.wait()
            assert transport.closes == 1
        else:
            assert transport.closes == 0
        assert lock.locked() and not first.done()
        with pytest.raises(AsyncProviderClosed) as rejected:
            await client.evaluate({}, {}, identity=rejected_id)
        assert rejected.value.identity is rejected_id
        assert rejected.value.delivery_phase == "not_sent"

        second = asyncio.create_task(client.aclose())
        await lock.second_attempted.wait()
        assert not second.done() and lock.locked()
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        assert second.cancelled() and not first.done()

        lock.release_first.set()
        transport.release_close.set()
        await first
        await client.aclose()
        assert transport.requests == 1
        assert transport.closes == (0 if borrowed else 1)
        if borrowed:
            assert not shared.is_closed
            response = await shared.get("https://example.invalid/owner")
            assert response.status_code == 200
            assert transport.requests == 2
            await shared.aclose()
            assert transport.closes == 1
        else:
            assert client.http_client.is_closed

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
