"""Offline coverage for a transport failure during provider shutdown."""
import asyncio

import httpx
import pytest

from jev_factorio.async_provider import AsyncProviderClosed, RequestIdentity
from jev_factorio.jev_client import AsyncJevClient


class CloseFailure(Exception):
    pass


class FailingCloseTransport(httpx.MockTransport):
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = []
        self.failure = CloseFailure("transport close failed")
        self.cleaned = False
        super().__init__(self.handle)

    async def handle(self, request):
        self.calls.append(("request", request.method, str(request.url)))
        self.entered.set()
        await self.release.wait()
        return httpx.Response(200, json={"answers": {"ok": True}}, request=request)

    async def aclose(self):
        self.calls.append(("close",))
        if sum(call[0] == "close" for call in self.calls) == 1:
            raise self.failure
        await super().aclose()
        self.cleaned = True


def identity(label):
    return RequestIdentity("session", "actor", "observation", label, label)


@pytest.mark.parametrize("borrowed", [False, True], ids=["owned", "borrowed"])
def test_close_failure_after_draining_and_owner_cleanup(borrowed):
    async def exercise():
        transport = FailingCloseTransport()
        shared = httpx.AsyncClient(transport=transport) if borrowed else None
        options = {"http_client": shared} if borrowed else {"transport": transport}
        client = AsyncJevClient(api_key="offline", max_concurrency=1, max_queue=1,
                                **options)
        active = queued = closing = None
        try:
            active_id = identity("active")
            active = asyncio.create_task(client.evaluate({}, {}, identity=active_id))
            await transport.entered.wait()
            queued_id = identity("queued")
            queued = asyncio.create_task(client.evaluate({}, {}, identity=queued_id))
            while client._waiting != 1:
                await asyncio.sleep(0)

            closing = asyncio.create_task(client.aclose())
            with pytest.raises(AsyncProviderClosed) as rejected:
                await queued
            assert rejected.value.identity is queued_id
            assert rejected.value.delivery_phase == "not_sent"
            assert not rejected.value.may_have_been_sent
            assert not active.done() and not closing.done()
            assert [call[0] for call in transport.calls] == ["request"]

            transport.release.set()
            result = await active
            assert result.identity is active_id
            assert result.answers == {"ok": True}
            if borrowed:
                await closing
                assert not shared.is_closed
                assert [call[0] for call in transport.calls] == ["request"]
            else:
                with pytest.raises(CloseFailure) as raised:
                    await closing
                assert raised.value is transport.failure
                assert client.http_client.is_closed
                assert not transport.cleaned
                assert [call[0] for call in transport.calls] == ["request", "close"]

            rejected_id = identity("after-close")
            with pytest.raises(AsyncProviderClosed) as rejected:
                await client.evaluate({}, {}, identity=rejected_id)
            assert rejected.value.identity is rejected_id
            assert rejected.value.delivery_phase == "not_sent"
            assert not rejected.value.may_have_been_sent
            await client.aclose()
            await client.aclose()

            if borrowed:
                assert [call[0] for call in transport.calls] == ["request"]
                with pytest.raises(CloseFailure) as raised:
                    await shared.aclose()
                assert raised.value is transport.failure
                assert shared.is_closed and not transport.cleaned
                await shared.aclose()
            # HTTPX marks its client closed before awaiting the transport, so
            # its owner must finish a failed transport cleanup directly.
            assert [call[0] for call in transport.calls] == ["request", "close"]
            await transport.aclose()
            assert transport.cleaned
            await client.aclose()
            await client.http_client.aclose()
            assert [call[0] for call in transport.calls] == ["request", "close", "close"]
        finally:
            transport.release.set()
            tasks = [task for task in (active, queued, closing) if task is not None]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await client.aclose()
            except CloseFailure:
                pass
            if shared is not None:
                try:
                    await shared.aclose()
                except CloseFailure:
                    pass
            if not transport.cleaned:
                try:
                    await transport.aclose()
                except CloseFailure:
                    await transport.aclose()

    asyncio.run(asyncio.wait_for(exercise(), timeout=5))
