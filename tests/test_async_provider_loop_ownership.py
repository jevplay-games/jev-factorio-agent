"""The provider's loop binding protects admission and client ownership."""
import asyncio

import httpx
import pytest

from jev_factorio.async_provider import AsyncProviderClient, RequestIdentity


class CountingTransport(httpx.MockTransport):
    def __init__(self):
        self.sends = 0
        self.closes = 0
        super().__init__(self.handle)

    def handle(self, request):
        self.sends += 1
        return httpx.Response(200, json={"ok": True}, request=request)

    async def aclose(self):
        self.closes += 1
        await super().aclose()


@pytest.mark.parametrize("borrowed", [False, True], ids=["owned", "borrowed"])
@pytest.mark.parametrize("bind_by", ["context", "request"])
def test_provider_rejects_other_loop_without_sending_or_closing(borrowed, bind_by):
    owner = asyncio.new_event_loop()
    other = asyncio.new_event_loop()
    transport = CountingTransport()
    shared = httpx.AsyncClient(transport=transport) if borrowed else None
    options = {"http_client": shared} if borrowed else {"transport": transport}
    client = AsyncProviderClient(**options)
    identity = RequestIdentity("session", "actor", "observation", "decision", "request")

    async def post():
        return await client.post_json(
            identity=identity, url="https://example.invalid/", headers={}, payload={"test": True}
        )

    async def enter():
        async with client:
            pytest.fail("foreign loop entered the provider context")

    try:
        if bind_by == "context":
            assert owner.run_until_complete(client.__aenter__()) is client
            expected_sends = 0
        else:
            body, digest = owner.run_until_complete(post())
            assert body == {"ok": True}
            assert len(digest) == 64
            expected_sends = 1
        assert transport.sends == expected_sends
        assert transport.closes == 0

        for operation in (post, enter, client.aclose):
            with pytest.raises(RuntimeError, match="bound to one event loop"):
                other.run_until_complete(operation())
            assert transport.sends == expected_sends
            assert transport.closes == 0
            assert not client.http_client.is_closed

        body, digest = owner.run_until_complete(post())
        assert body == {"ok": True}
        assert len(digest) == 64
        assert transport.sends == expected_sends + 1
        assert transport.closes == 0
        owner.run_until_complete(client.aclose())
        owner.run_until_complete(client.aclose())
        assert transport.closes == (0 if borrowed else 1)
        assert client.http_client.is_closed is (not borrowed)
        if borrowed:
            response = owner.run_until_complete(shared.get("https://example.invalid/owner"))
            assert response.json() == {"ok": True}
            assert transport.sends == expected_sends + 2
            assert transport.closes == 0
            owner.run_until_complete(shared.aclose())
            assert transport.closes == 1
        else:
            assert transport.sends == expected_sends + 1
    finally:
        try:
            owner.run_until_complete(client.aclose())
        finally:
            try:
                if shared is not None:
                    owner.run_until_complete(shared.aclose())
            finally:
                owner.close()
                other.close()
