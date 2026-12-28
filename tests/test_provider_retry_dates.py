"""Retry-After behavior is independent of the host timezone and restart time."""
import asyncio
import time

import httpx
import pytest
import requests

from jev_factorio.jev_client import AsyncJevClient
from jev_factorio.provider_decision_wal import ProviderDecisionWAL
from jev_factorio.provider_health import ProviderBlocked, ProviderCircuit
from test_async_provider_wal import Clock, QUESTIONS, STATE, _identity
from test_reliability_provider import Client


# The clock is 1970-01-01 00:16:40 UTC. asctime is a valid obsolete HTTP date.
CASES = [
    ("Thu Jan  1 00:16:52 1970", 12),
    ("Thursday, 01-Jan-70 00:16:52 GMT", 12),
    ("Thu, 01 Jan 1970 00:16:52 GMT", 12),
    ("Thu, 01 Jan 1970 00:00:00 GMT", 0),
    ("not a date", None),
    ("Fri, 31 Dec 9999 23:59:59 GMT", 3600),
    ("120", 120),
    ("NaN", None),
]


@pytest.fixture(autouse=True)
def non_utc_timezone(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("timezone control unavailable")
    monkeypatch.setenv("TZ", "UTC+08")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("status,kind", [(429, "rate_limit"), (529, "service_network")])
@pytest.mark.parametrize("header,seconds", CASES)
def test_sync_and_async_circuits(tmp_path, status, kind, header, seconds):
    clock = Clock()
    response = requests.Response()
    response.status_code = status
    response.headers["Retry-After"] = header
    error = requests.HTTPError(response=response)
    sync = ProviderCircuit(Client(error), clock=clock)
    with pytest.raises(ProviderBlocked) as blocked:
        sync.evaluate(STATE, QUESTIONS)
    assert blocked.value.state["category"] == kind
    expected = 1000 + max(sync._delay(kind, 1), seconds or 0)
    assert sync.state["next_probe_at"] == expected

    async def run():
        calls = []
        def handler(request):
            calls.append(request)
            return httpx.Response(status, headers={"Retry-After": header}, request=request)
        client = AsyncJevClient(api_key="offline", transport=httpx.MockTransport(handler))
        circuit = ProviderCircuit(client, tmp_path / "health.json", clock=clock)
        try:
            with pytest.raises(ProviderBlocked) as blocked:
                await circuit.evaluate_async(STATE, QUESTIONS, identity=_identity("async"))
            assert blocked.value.state["category"] == kind
            assert circuit.state["next_probe_at"] == expected
            assert len(calls) == 1
        finally:
            await client.aclose()
    asyncio.run(run())


@pytest.mark.parametrize("status,kind", [(429, "rate_limit"), (529, "service_network")])
@pytest.mark.parametrize("header,seconds", CASES)
def test_lease_recovery_retains_receipt_clock(tmp_path, monkeypatch, status, kind, header, seconds):
    clock = Clock()
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(status, headers={"Retry-After": header}, text="private-body", request=request)

    async def run():
        path = tmp_path / "health.json"
        wal = ProviderDecisionWAL.initialize(tmp_path / "wal.json")
        identity = _identity("lease")
        client = AsyncJevClient(api_key="offline", transport=httpx.MockTransport(handler))
        circuit = ProviderCircuit(client, path, clock=clock)
        lease = circuit.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
        save = circuit._save
        def fail_after_response():
            if circuit.state["in_flight"] is None:
                raise OSError("injected write failure")
            save()
        monkeypatch.setattr(circuit, "_save", fail_after_response)
        try:
            with pytest.raises(OSError, match="injected"):
                await circuit.evaluate_async(STATE, QUESTIONS, identity=identity, decision_lease=lease)
            record = lease.inspect()
            assert record.error_category == kind
            assert record.http_status == status
            if seconds is None:
                assert record.cooldown is None
            else:
                assert dict(record.cooldown) == {"received_at": 1000.0, "retry_after_seconds": seconds}
            assert "Retry-After" not in wal.path.read_text()
            if not header.isdigit():
                assert header not in wal.path.read_text()
            assert "private-body" not in wal.path.read_text()
        finally:
            await client.aclose()
        clock.now = 1001.0
        client = AsyncJevClient(api_key="offline", transport=httpx.MockTransport(handler))
        recovered = ProviderCircuit(client, path, clock=clock)
        lease = recovered.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
        try:
            with pytest.raises(ProviderBlocked) as blocked:
                await recovered.evaluate_async(STATE, QUESTIONS, identity=identity, decision_lease=lease)
            assert blocked.value.state["category"] == kind
            assert blocked.value.state["next_probe_at"] == 1000 + max(recovered._delay(kind, 1), seconds or 0)
            assert len(calls) == 1
            clock.now = 1002.0
            with pytest.raises(ProviderBlocked) as again:
                await recovered.evaluate_async(STATE, QUESTIONS, identity=identity, decision_lease=lease)
            assert again.value.state["next_probe_at"] == blocked.value.state["next_probe_at"]
            assert len(calls) == 1
        finally:
            await client.aclose()
    asyncio.run(run())


def test_unusable_timestamp_preserves_http_failure(monkeypatch):
    from jev_factorio import provider_health

    def unavailable_timestamp(_raw):
        raise OSError("platform cannot represent this date")

    monkeypatch.setattr(provider_health, "parsedate_to_datetime", unavailable_timestamp)
    response = requests.Response()
    response.status_code = 429
    response.headers["Retry-After"] = "date"
    circuit = ProviderCircuit(Client(requests.HTTPError(response=response)), clock=Clock())
    with pytest.raises(ProviderBlocked) as blocked:
        circuit.evaluate(STATE, QUESTIONS)
    assert blocked.value.state["category"] == "rate_limit"
    assert blocked.value.state["next_probe_at"] == 1005


@pytest.mark.parametrize("asynchronous", [False, True])
def test_slow_failure_with_timezone_free_date_uses_receipt_time(tmp_path, asynchronous):
    from test_provider_slow_failure import Clock as SlowClock, SlowAsyncClient, SlowClient, invoke

    clock = SlowClock()
    # The response arrives at 1100; the obsolete date denotes 1250 UTC.
    client = (SlowAsyncClient if asynchronous else SlowClient)(
        clock, "Thu Jan  1 00:20:50 1970"
    )
    circuit = ProviderCircuit(client, tmp_path / "health.json", clock=clock)
    with pytest.raises(ProviderBlocked):
        invoke(circuit, asynchronous)
    assert circuit.state["next_probe_at"] == 1250


@pytest.mark.parametrize("status", [429, 529])
@pytest.mark.parametrize("header,delay", [(None, 5), ("invalid", 5), ("2", 5), ("12", 12)])
def test_slow_leased_failure_blocks_fresh_requests_until_live_deadline(tmp_path, status, header, delay):
    async def run():
        clock = Clock()
        calls = []

        def handler(request):
            calls.append(request)
            if len(calls) == 1:
                clock.now = 1100
            headers = {} if header is None else {"Retry-After": header}
            return httpx.Response(status, headers=headers, request=request)

        client = AsyncJevClient(api_key="offline", transport=httpx.MockTransport(handler))
        path = tmp_path / "health.json"
        wal = ProviderDecisionWAL.initialize(tmp_path / "wal.json")
        circuit = ProviderCircuit(client, path, clock=clock)

        async def request(label):
            identity = _identity(label)
            lease = circuit.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
            return await circuit.evaluate_async(STATE, QUESTIONS, identity=identity, decision_lease=lease)

        try:
            with pytest.raises(ProviderBlocked) as first:
                await request("first")
            assert first.value.called
            assert circuit.state["next_probe_at"] == 1100 + delay
            for now in (1100, 1100 + delay - 0.01):
                clock.now = now
                circuit = ProviderCircuit(client, path, clock=clock)
                with pytest.raises(ProviderBlocked) as blocked:
                    await request("fresh")
                assert not blocked.value.called
                assert len(calls) == 1
            clock.now = 1100 + delay
            with pytest.raises(ProviderBlocked) as probe:
                await request("probe")
            assert probe.value.called
            assert len(calls) == 2
        finally:
            await client.aclose()

    asyncio.run(run())


@pytest.mark.parametrize("status", [429, 529])
@pytest.mark.parametrize("header,delay", [(None, 5), ("invalid", 5), ("2", 5), ("12", 12)])
@pytest.mark.parametrize("legacy", [False, True])
def test_slow_failure_recovery_preserves_minimum_backoff(tmp_path, monkeypatch, status, header, delay, legacy):
    async def run():
        clock = Clock()
        calls = []

        def handler(request):
            calls.append(request)
            clock.now = 1100
            return httpx.Response(status, headers={} if header is None else {"Retry-After": header},
                                  request=request)

        client = AsyncJevClient(api_key="offline", transport=httpx.MockTransport(handler))
        path = tmp_path / "health.json"
        wal = ProviderDecisionWAL.initialize(tmp_path / "wal.json")
        if legacy:
            record_error = wal.record_error

            def old_record(*args, **kwargs):
                kwargs.pop("failure_at", None)
                return record_error(*args, **kwargs)

            monkeypatch.setattr(wal, "record_error", old_record)
        circuit = ProviderCircuit(client, path, clock=clock)
        identity = _identity("original")
        lease = circuit.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
        save = circuit._save

        def fail_commit():
            if circuit.state["in_flight"] is None:
                raise OSError("injected write failure")
            save()

        monkeypatch.setattr(circuit, "_save", fail_commit)
        try:
            with pytest.raises(OSError, match="injected"):
                await circuit.evaluate_async(STATE, QUESTIONS, identity=identity, decision_lease=lease)
            assert lease.inspect().failure_at == (None if legacy else 1100)
            clock.now = 1101
            recovered = ProviderCircuit(client, path, clock=clock)
            lease = recovered.prepare_decision_lease(wal, STATE, QUESTIONS, identity=identity)
            with pytest.raises(ProviderBlocked) as blocked:
                await recovered.evaluate_async(STATE, QUESTIONS, identity=identity, decision_lease=lease)
            expected = max(1101 + 5 if legacy else 1100 + 5, 1100 + delay)
            assert blocked.value.state["next_probe_at"] == expected
            clock.now = expected - 0.1
            recovered = ProviderCircuit(client, path, clock=clock)
            with pytest.raises(ProviderBlocked) as again:
                await recovered.evaluate_async(STATE, QUESTIONS, identity=identity, decision_lease=lease)
            assert again.value.state["next_probe_at"] == expected
            fresh = _identity("fresh")
            fresh_lease = recovered.prepare_decision_lease(wal, STATE, QUESTIONS, identity=fresh)
            with pytest.raises(ProviderBlocked) as fresh_blocked:
                await recovered.evaluate_async(STATE, QUESTIONS, identity=fresh, decision_lease=fresh_lease)
            assert not fresh_blocked.value.called
            assert len(calls) == 1
        finally:
            await client.aclose()

    asyncio.run(run())
