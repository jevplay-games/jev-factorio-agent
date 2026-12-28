"""Loop-level retry, deadline and owner gate decisions without provider I/O."""
import asyncio
from types import SimpleNamespace

import pytest
import requests

from jev_factorio import loop as loop_module
from jev_factorio.loop import AgentLoop


VERIFIED = {"action": "idle", "verification": {"verified": True}}


def http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"HTTP {status}", response=response)


class ScriptedLoop(AgentLoop):
    async_decisions = True
    tick_seconds = 2

    def __init__(self, script, gate_allows=False):
        self.gate_allows = gate_allows
        self.script = iter(script)
        self.started = 0
        self.gates = []

    def step(self):
        self.started += 1
        item = next(self.script)  # An unexpected extra step fails the test.
        if isinstance(item, Exception):
            raise item
        return item

    async def step_async(self):
        return self.step()

    def gate(self, controller, completed, record):
        assert controller is self
        self.gates.append((completed, record))
        return self.gate_allows


def run_pair(monkeypatch, script, *, steps, duration_seconds, gate_allows=False):
    """Use independent clocks and scripts for the sync and async runs."""
    results = []
    for asynchronous in (False, True):
        clock = SimpleNamespace(now=100.0)
        sleeps = []
        monkeypatch.setattr(loop_module, "time", SimpleNamespace(monotonic=lambda: clock.now))

        def sleep(delay):
            sleeps.append(delay)
            clock.now += delay

        async def async_sleep(delay):
            sleep(delay)
            await asyncio.sleep(0)  # Yield to the caller without a real delay.

        monkeypatch.setattr(loop_module, "_interruptible_sleep", sleep)
        monkeypatch.setattr(loop_module, "_async_interruptible_sleep", async_sleep)
        controller = ScriptedLoop(script(), gate_allows)
        error = None
        try:
            if asynchronous:
                asyncio.run(controller.run_async(steps=steps, duration_seconds=duration_seconds,
                                                 after_step=controller.gate))
            else:
                controller.run(steps=steps, duration_seconds=duration_seconds,
                               after_step=controller.gate)
        except requests.RequestException as exc:
            error = exc.response.status_code
        results.append((controller.started, controller.gates, sleeps, clock.now, error))
    assert results[0] == results[1]
    return results[0]


@pytest.mark.parametrize("status", [429, 503])
def test_retry_then_verified_step_is_refused_by_gate(monkeypatch, status):
    result = run_pair(monkeypatch, lambda: [http_error(status), VERIFIED],
                      steps=4, duration_seconds=90)
    assert result == (2, [(1, VERIFIED)], [30], 130, None)


@pytest.mark.parametrize("status", [429, 503])
def test_deadline_truncates_retry_wait_and_prevents_another_step(monkeypatch, status):
    result = run_pair(monkeypatch, lambda: [http_error(status), VERIFIED],
                      steps=4, duration_seconds=5)
    assert result == (1, [], [5], 105, None)


def test_permanent_client_error_propagates_without_sleep_or_gate(monkeypatch):
    result = run_pair(monkeypatch, lambda: [http_error(400), VERIFIED],
                      steps=4, duration_seconds=90)
    assert result == (1, [], [], 100, 400)


def test_step_bound_alone_propagates_transient_error(monkeypatch):
    result = run_pair(monkeypatch, lambda: [http_error(429), VERIFIED],
                      steps=4, duration_seconds=None)
    assert result == (1, [], [], 100, 429)


def test_step_bound_alone_honors_gate(monkeypatch):
    result = run_pair(monkeypatch, lambda: [VERIFIED, VERIFIED],
                      steps=4, duration_seconds=None)
    assert result == (1, [(1, VERIFIED)], [], 100, None)


def test_step_bound_alone_stops_after_allowed_steps(monkeypatch):
    second = {"action": "mine", "verification": {"verified": True}}
    result = run_pair(monkeypatch, lambda: [VERIFIED, second],
                      steps=2, duration_seconds=None, gate_allows=True)
    assert result == (2, [(1, VERIFIED)], [2, 2], 104, None)


def test_cancellation_during_retry_sleep_stops_without_gate_or_another_step(monkeypatch):
    async def exercise():
        sleep_started = asyncio.Event()
        release_sleep = asyncio.Event()
        waits = []

        async def blocking_sleep(delay):
            waits.append(delay)
            sleep_started.set()
            await release_sleep.wait()

        monkeypatch.setattr(loop_module, "time", SimpleNamespace(monotonic=lambda: 100.0))
        monkeypatch.setattr(loop_module, "_async_interruptible_sleep", blocking_sleep)
        controller = ScriptedLoop([http_error(429), VERIFIED])
        task = asyncio.create_task(controller.run_async(
            steps=4, duration_seconds=90, after_step=controller.gate))
        await sleep_started.wait()
        assert waits == [30]
        assert controller.started == 1
        assert controller.gates == []
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
        assert controller.started == 1
        assert controller.gates == []
        assert not release_sleep.is_set()

    asyncio.run(exercise())
