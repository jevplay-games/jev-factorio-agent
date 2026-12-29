"""Owned provider close survives cancellation once HTTPX starts cleanup."""
import asyncio

import httpx
import pytest

from jev_factorio.jev_client import AsyncJevClient


class ControlledTransport(httpx.AsyncBaseTransport):
    def __init__(self, *, failure=None):
        self.close_entered = asyncio.Event()
        self.close_finished = asyncio.Event()
        self.release_close = asyncio.Event()
        self.close_calls = 0
        self.failure = failure

    async def handle_async_request(self, request):
        return httpx.Response(200, json={"answers": {"ok": True}}, request=request)

    async def aclose(self):
        self.close_calls += 1
        self.close_entered.set()
        try:
            await self.release_close.wait()
            if self.failure is not None:
                raise self.failure
        finally:
            self.close_finished.set()


class ObservedLock(asyncio.Lock):
    def __init__(self):
        super().__init__()
        self.second_attempted = asyncio.Event()
        self.attempts = 0

    async def __aenter__(self):
        self.attempts += 1
        if self.attempts == 2:
            self.second_attempted.set()
        return await super().__aenter__()


def test_owned_close_defers_repeated_cancellation_and_coordinates_callers():
    async def exercise():
        transport = ControlledTransport()
        client = AsyncJevClient(api_key="offline", transport=transport)
        lock = ObservedLock()
        client._close_lock = lock
        first = asyncio.create_task(client.aclose())
        await transport.close_entered.wait()
        first.cancel()
        first.cancel()
        second = asyncio.create_task(client.aclose())
        await lock.second_attempted.wait()
        assert transport.close_calls == 1
        assert not first.done() and not second.done()
        transport.release_close.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert transport.close_finished.is_set()
        await second
        await client.aclose()
        assert transport.close_calls == 1
        assert client.http_client.is_closed

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_borrowed_close_does_not_close_client():
    async def exercise():
        transport = ControlledTransport()
        shared = httpx.AsyncClient(transport=transport)
        client = AsyncJevClient(api_key="offline", http_client=shared)
        await client.aclose()
        await client.aclose()
        assert not shared.is_closed
        assert transport.close_calls == 0
        transport.release_close.set()
        await shared.aclose()

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))


def test_owned_close_failure_propagates_after_deferred_cancellation():
    async def exercise():
        failure = RuntimeError("close failed")
        transport = ControlledTransport(failure=failure)
        client = AsyncJevClient(api_key="offline", transport=transport)
        first = asyncio.create_task(client.aclose())
        await transport.close_entered.wait()
        first.cancel()
        transport.release_close.set()
        with pytest.raises(RuntimeError, match="close failed") as raised:
            await first
        assert raised.value is failure
        assert transport.close_calls == 1
        await client.aclose()
        assert transport.close_calls == 1

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
