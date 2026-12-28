"""Cooldowns start when a slow provider failure is received, offline."""
import asyncio
from email.utils import formatdate

import pytest
import requests

from jev_factorio.async_provider import RequestIdentity
from jev_factorio.provider_health import ProviderBlocked, ProviderCircuit


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


def failure(header):
    if header is None:
        return requests.Timeout("offline timeout")
    response = requests.Response()
    response.status_code = 429
    response.headers["Retry-After"] = header
    return requests.HTTPError(response=response)


class SlowClient:
    model = "offline"

    def __init__(self, clock, header):
        self.clock, self.header, self.calls = clock, header, 0

    def evaluate(self, state, questions):
        self.calls += 1
        self.clock.now += 100
        raise failure(self.header)


class SlowAsyncClient(SlowClient):
    async def evaluate(self, state, questions, *, identity, deadline=None):
        self.calls += 1
        self.clock.now += 100
        raise failure(self.header)


IDENTITY = RequestIdentity(session_id="session", actor_id="actor", observation_id="observation",
                           decision_id="decision", request_id="request")


def invoke(circuit, asynchronous):
    if asynchronous:
        return asyncio.run(circuit.evaluate_async({}, {}, identity=IDENTITY))
    return circuit.evaluate({}, {})


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("header,delay", [
    (None, 5), ("120", 120), ("99999", 3600),
    (formatdate(1250, usegmt=True), 150),
    (formatdate(1020, usegmt=True), 5),
])
def test_slow_failure_cooldown_and_expiry(tmp_path, asynchronous, header, delay):
    clock = Clock()
    client = (SlowAsyncClient if asynchronous else SlowClient)(clock, header)
    path = tmp_path / "health.json"
    circuit = ProviderCircuit(client, path, clock=clock)
    with pytest.raises(ProviderBlocked) as first:
        invoke(circuit, asynchronous)
    assert first.value.called
    assert circuit.state["next_probe_at"] == 1100 + delay
    incident = circuit.state["incident_id"]
    assert circuit.state["first_failure_at"] == 1000
    for now in (1100, 1100 + delay - 0.01):
        clock.now = now
        circuit = ProviderCircuit(client, path, clock=clock)
        with pytest.raises(ProviderBlocked) as blocked:
            invoke(circuit, asynchronous)
        assert not blocked.value.called
        assert client.calls == 1
        assert circuit.state["incident_id"] == incident
    clock.now = 1100 + delay
    with pytest.raises(ProviderBlocked) as probe:
        invoke(circuit, asynchronous)
    assert probe.value.called and client.calls == 2
    assert circuit.state["incident_id"] == incident
    assert circuit.state["attempts"] == 2
    assert circuit.state["next_probe_at"] >= clock.now + 10


@pytest.mark.parametrize("asynchronous", [False, True])
def test_slow_failures_exhaust_budget(tmp_path, asynchronous):
    clock = Clock()
    client = (SlowAsyncClient if asynchronous else SlowClient)(clock, None)
    path = tmp_path / "health.json"
    for attempt in range(1, 9):
        circuit = ProviderCircuit(client, path, clock=clock)
        with pytest.raises(ProviderBlocked) as blocked:
            invoke(circuit, asynchronous)
        assert blocked.value.called and circuit.state["attempts"] == attempt
        clock.now = circuit.state["next_probe_at"]
    clock.now += 10000
    circuit = ProviderCircuit(client, path, clock=clock)
    with pytest.raises(ProviderBlocked) as blocked:
        invoke(circuit, asynchronous)
    assert not blocked.value.called and client.calls == 8
    assert circuit.state["phase"] == "exhausted"


@pytest.mark.parametrize("asynchronous", [False, True])
def test_failed_result_write_retains_reservation(tmp_path, monkeypatch, asynchronous):
    clock = Clock()
    client = (SlowAsyncClient if asynchronous else SlowClient)(clock, "120")
    path = tmp_path / "health.json"
    circuit = ProviderCircuit(client, path, clock=clock)
    save = circuit._save
    writes = 0

    def fail_result_write():
        nonlocal writes
        writes += 1
        if writes == 2:
            raise OSError("result write failed")
        save()

    monkeypatch.setattr(circuit, "_save", fail_result_write)
    with pytest.raises(OSError, match="result write failed"):
        invoke(circuit, asynchronous)
    assert circuit.state["in_flight"] is not None
    restarted = ProviderCircuit(client, path, clock=clock)
    with pytest.raises(ProviderBlocked) as blocked:
        invoke(restarted, asynchronous)
    assert not blocked.value.called and client.calls == 1
    assert restarted.state["category"] == "unknown_outcome"
    assert restarted.state["phase"] == "exhausted"
