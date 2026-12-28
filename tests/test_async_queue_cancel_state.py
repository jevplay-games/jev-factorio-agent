import asyncio
import time

import httpx
import pytest

from jev_factorio.async_provider import (
    AsyncProviderCancelled,
    AsyncProviderClient,
    AsyncProviderDeadlineExceeded,
    RequestIdentity,
)


def identity(name):
    return RequestIdentity('session', 'actor', 'observation', 'decision', name)


@pytest.mark.parametrize('prior_cancel', [False, True])
def test_expiry_preserves_cancellation_count_and_same_task_can_reuse_client(prior_cancel):
    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()
        sent = []

        async def handler(request):
            sent.append(request.url.path)
            if request.url.path == '/holder':
                entered.set()
                await release.wait()
            return httpx.Response(200, json={})

        client = AsyncProviderClient(transport=httpx.MockTransport(handler),
                                     max_concurrency=1, max_queue=2)

        async def post(name, deadline=None):
            return await client.post_json(identity=identity(name),
                                          url='https://offline.invalid/' + name,
                                          headers={}, payload={}, deadline=deadline)

        holder = asyncio.create_task(post('holder'))
        await entered.wait()

        async def expire_and_reuse():
            task = asyncio.current_task()
            if prior_cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.sleep(0)
            baseline = task.cancelling() if hasattr(task, 'cancelling') else None
            with pytest.raises(AsyncProviderDeadlineExceeded) as error:
                await post('expired', time.monotonic() + 0.04)
            assert error.value.delivery_phase == 'not_sent'
            if baseline is not None:
                assert task.cancelling() == baseline
            release.set()
            await post('successor')

        await asyncio.wait_for(expire_and_reuse(), 2)
        await holder
        await asyncio.wait_for(client.aclose(), 2)
        assert sent == ['/holder', '/successor']
        assert client._active == client._waiting == 0
        assert client.http_client.is_closed

    asyncio.run(exercise())


def test_external_cancel_during_deadline_lock_reacquisition_wins():
    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()
        waiting = asyncio.Event()
        sent = []

        async def handler(request):
            sent.append(request.url.path)
            if request.url.path == '/holder':
                entered.set()
                await release.wait()
            return httpx.Response(200, json={})

        client = AsyncProviderClient(transport=httpx.MockTransport(handler),
                                     max_concurrency=1, max_queue=2)

        async def post(name, deadline=None):
            return await client.post_json(identity=identity(name),
                                          url='https://offline.invalid/' + name,
                                          headers={}, payload={}, deadline=deadline)

        holder = asyncio.create_task(post('holder'))
        await entered.wait()
        original_wait = client._condition.wait

        async def observed_wait():
            waiting.set()
            return await original_wait()

        client._condition.wait = observed_wait
        queued = asyncio.create_task(post('expired', time.monotonic() + 0.05))
        await asyncio.wait_for(waiting.wait(), 2)
        await client._condition.acquire()
        try:
            await asyncio.sleep(0.1)
            assert not queued.done()
            queued.cancel()
            await asyncio.sleep(0)
            assert not queued.done()
        finally:
            client._condition.release()
        with pytest.raises(AsyncProviderCancelled) as error:
            await asyncio.wait_for(queued, 2)
        assert error.value.identity == identity('expired')
        assert error.value.delivery_phase == 'not_sent'
        client._condition.wait = original_wait
        successor = asyncio.create_task(post('successor'))
        release.set()
        await asyncio.wait_for(asyncio.gather(holder, successor), 2)
        await asyncio.wait_for(client.aclose(), 2)
        assert sent == ['/holder', '/successor']
        assert client._active == client._waiting == 0
        assert client.http_client.is_closed

    asyncio.run(exercise())
