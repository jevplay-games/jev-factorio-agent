"""Request snapshots reject keys that JSON would silently coerce."""
import asyncio
import hashlib
import json

import httpx
import pytest

from jev_factorio.async_provider import RequestIdentity
from jev_factorio.jev_client import AsyncJevClient


def identity(name):
    return RequestIdentity('session', 'actor', 'observation', 'decision', name)


@pytest.mark.parametrize('bad', [
    {1: 'integer'}, {True: 'boolean'}, {None: 'null'},
    {1: 'integer', '1': 'string'}, {False: 'boolean', 'false': 'string'},
    {None: 'null', 'null': 'string'},
])
@pytest.mark.parametrize('field', ['state', 'questions'])
@pytest.mark.parametrize('busy', [False, True])
def test_invalid_nested_keys_fail_before_admission_and_valid_request_survives(bad, field, busy):
    async def exercise():
        entered = asyncio.Event()
        release = asyncio.Event()
        sent = []

        async def handler(request):
            sent.append(json.loads(request.content))
            if sent[-1]['state'].get('hold'):
                entered.set()
                await release.wait()
            return httpx.Response(200, json={'answers': {'ok': True}}, request=request)

        client = AsyncJevClient(api_key='offline', model='model',
                                transport=httpx.MockTransport(handler),
                                max_concurrency=1, max_queue=0)
        active = None
        try:
            if busy:
                active = asyncio.create_task(client.evaluate(
                    {'hold': True}, {}, identity=identity('active')))
                await asyncio.wait_for(entered.wait(), 2)
            before = list(sent)
            state, questions = {}, {}
            (state if field == 'state' else questions)['nested'] = [{'data': bad}]
            with pytest.raises(ValueError, match='string'):
                await client.evaluate(state, questions, identity=identity('invalid'))
            assert sent == before
            assert client._waiting == 0
            assert client._active == int(busy)
            if active:
                release.set()
                await active

            state = {'世界': ['雪', {'n': 2, 'flag': True, 'empty': None, 'f': 1.5}]}
            questions = {'ok': {'type': 'choice', 'options': ['是', '否']}}
            expected = {'state': state, 'questions': questions, 'model': 'model'}
            result = await client.evaluate(state, questions, identity=identity('valid'))
            digest = hashlib.sha256(json.dumps(expected, ensure_ascii=False, allow_nan=False,
                                               sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            assert sent[-1] == expected
            assert result.identity == identity('valid')
            assert result.request_payload_sha256 == digest
            assert result.answers['ok'] is True
        finally:
            release.set()
            if active and not active.done():
                await active
            await client.aclose()

    asyncio.run(exercise())


def test_queued_request_is_detached_from_caller_mutations():
    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        sent = []

        async def handler(request):
            sent.append(json.loads(request.content))
            if len(sent) == 1:
                entered.set()
                await release.wait()
            return httpx.Response(200, json={'answers': {}}, request=request)

        client = AsyncJevClient(api_key='offline', transport=httpx.MockTransport(handler),
                                max_concurrency=1, max_queue=1)
        first = asyncio.create_task(client.evaluate({}, {}, identity=identity('first')))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            state = {'nested': [{'value': 'before'}]}
            second = asyncio.create_task(client.evaluate(state, {}, identity=identity('second')))
            for _ in range(100):
                if client._waiting:
                    break
                await asyncio.sleep(0)
            assert client._waiting == 1
            state['nested'][0]['value'] = 'after'
            release.set()
            await first
            result = await second
            assert sent[1]['state'] == {'nested': [{'value': 'before'}]}
            assert result.identity == identity('second')
        finally:
            release.set()
            await client.aclose()

    asyncio.run(exercise())
