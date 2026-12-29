"""Durable probe ceilings reject contradictory on-disk evidence."""
import asyncio
import json

import pytest
import requests

from jev_factorio.async_provider import RequestIdentity
from jev_factorio.operational_safety import SafetyStateError, atomic_json
from jev_factorio.provider_health import ProviderBlocked, ProviderCircuit


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class Client:
    model = "model"
    base_url = "https://example.invalid"

    def __init__(self, status=403):
        self.status = status
        self.calls = 0

    def evaluate(self, state, questions):
        self.calls += 1
        if self.status is None:
            return {}
        response = requests.Response()
        response.status_code = self.status
        raise requests.HTTPError(response=response)


class AsyncClient(Client):
    async def evaluate(self, state, questions, *, identity, deadline=None):
        return super().evaluate(state, questions)


def fail(circuit, clock, count):
    for _ in range(count):
        with pytest.raises(ProviderBlocked) as blocked:
            circuit.evaluate({}, {})
        assert blocked.value.called
        clock.now += 4000


def write_change(path, field, value):
    state = json.loads(path.read_text())
    state[field] = value
    atomic_json(path, state)
    return path.read_bytes()


@pytest.mark.parametrize("field,value", [
    ("phase", "cooldown"),
    ("attempts", 4),
    ("budget_limit", 8),
    ("budget_category", "application_schema"),
])
@pytest.mark.parametrize("asynchronous", [False, True])
def test_corrupt_exhausted_restart_is_rejected_without_provider_call(tmp_path, field, value, asynchronous):
    path = tmp_path / "health.json"
    clock = Clock()
    seed = Client()
    fail(ProviderCircuit(seed, path, clock=clock), clock, 3)
    damaged = write_change(path, field, value)
    client = AsyncClient() if asynchronous else Client()
    with pytest.raises(SafetyStateError):
        circuit = ProviderCircuit(client, path, clock=clock)
        if asynchronous:
            asyncio.run(circuit.evaluate_async({}, {}, identity=RequestIdentity("s", "a", "o", "d")))
        else:
            circuit.evaluate({}, {})
    assert client.calls == 0
    assert path.read_bytes() == damaged


def test_refresh_rejects_corruption_without_changing_file(tmp_path):
    path = tmp_path / "health.json"
    clock = Clock()
    client = Client()
    circuit = ProviderCircuit(client, path, clock=clock)
    fail(circuit, clock, 3)
    damaged = write_change(path, "phase", "cooldown")
    with pytest.raises(SafetyStateError):
        circuit._refresh_decision_health_state()
    assert client.calls == 3
    assert path.read_bytes() == damaged


def test_last_reservation_and_exhausted_restart(tmp_path):
    path = tmp_path / "health.json"
    clock = Clock()
    client = Client()
    circuit = ProviderCircuit(client, path, clock=clock)
    fail(circuit, clock, 2)
    client.status = None
    assert ProviderCircuit(client, path, clock=clock).evaluate({}, {}) == {}
    assert client.calls == 3
    client.status = 403
    fail(ProviderCircuit(client, path, clock=clock), clock, 3)
    with pytest.raises(ProviderBlocked) as blocked:
        ProviderCircuit(client, path, clock=clock).evaluate({}, {})
    assert not blocked.value.called
    assert client.calls == 6


def test_narrowed_budget_can_have_more_attempts_than_new_limit(tmp_path):
    path = tmp_path / "health.json"
    clock = Clock()
    client = Client(429)
    circuit = ProviderCircuit(client, path, clock=clock)
    fail(circuit, clock, 4)
    client.status = 403
    fail(circuit, clock, 1)
    restored = ProviderCircuit(client, path, clock=clock)
    assert (restored.state["attempts"], restored.state["budget_limit"], restored.state["phase"]) == (5, 3, "exhausted")
    with pytest.raises(ProviderBlocked) as blocked:
        restored.evaluate({}, {})
    assert not blocked.value.called
    assert client.calls == 5


def test_legacy_budget_fields_and_authorized_reset(tmp_path):
    path = tmp_path / "health.json"
    clock = Clock()
    client = Client()
    circuit = ProviderCircuit(client, path, clock=clock)
    fail(circuit, clock, 1)
    legacy = json.loads(path.read_text())
    legacy.pop("budget_category")
    legacy.pop("budget_limit")
    atomic_json(path, legacy)
    circuit = ProviderCircuit(client, path, clock=clock)
    fail(circuit, clock, 2)
    atomic_json(tmp_path / "provider-authorization.json", {
        "request_id": "11111111-1111-4111-8111-111111111111",
        "incident_id": circuit.state["incident_id"], "evidence_sha256": "a" * 64,
    })
    circuit._authorization()
    assert circuit.state["attempts"] == 0
    circuit = ProviderCircuit(client, path, clock=clock)
    fail(circuit, clock, 1)


def test_last_attempt_reservation_survives_restart_without_replay(tmp_path):
    path = tmp_path / "health.json"
    clock = Clock()
    client = Client()
    circuit = ProviderCircuit(client, path, clock=clock)
    fail(circuit, clock, 2)

    def crash(state, questions):
        client.calls += 1
        raise SystemExit("interrupted")

    client.evaluate = crash
    with pytest.raises(SystemExit):
        circuit.evaluate({}, {})
    reservation = json.loads(path.read_text())
    assert reservation["attempts"] == 3
    assert reservation["phase"] == "exhausted"
    assert reservation["in_flight"] is not None
    restored = ProviderCircuit(client, path, clock=clock)
    with pytest.raises(ProviderBlocked) as blocked:
        restored.evaluate({}, {})
    assert not blocked.value.called
    assert restored.state["phase"] == "exhausted"
    assert client.calls == 3


def test_async_final_probe_is_charged_and_exhausted_on_restart(tmp_path):
    path = tmp_path / "health.json"
    clock = Clock()
    seed = Client()
    fail(ProviderCircuit(seed, path, clock=clock), clock, 2)
    client = AsyncClient()
    circuit = ProviderCircuit(client, path, clock=clock)
    with pytest.raises(ProviderBlocked) as blocked:
        asyncio.run(circuit.evaluate_async({}, {}, identity=RequestIdentity("s", "a", "o", "d")))
    assert blocked.value.called
    assert circuit.state["attempts"] == 3
    restarted = ProviderCircuit(client, path, clock=clock)
    with pytest.raises(ProviderBlocked) as blocked:
        asyncio.run(restarted.evaluate_async({}, {}, identity=RequestIdentity("s", "a", "o", "d")))
    assert not blocked.value.called
    assert client.calls == 1


@pytest.mark.parametrize("field,value", [
    ("phase", "exhausted"),
    ("attempts", 0),
    ("budget_limit", 1),
    ("category", "application_schema"),
])
def test_contradictory_cooldown_is_rejected_on_restart(tmp_path, field, value):
    path = tmp_path / "health.json"
    clock = Clock()
    client = Client()
    fail(ProviderCircuit(client, path, clock=clock), clock, 1)
    damaged = write_change(path, field, value)
    with pytest.raises(SafetyStateError):
        ProviderCircuit(client, path, clock=clock)
    assert client.calls == 1
    assert path.read_bytes() == damaged
