"""Offline parity checks for the synchronous and async loop retry policy."""
from __future__ import annotations

import asyncio
from collections import deque
from types import SimpleNamespace

import pytest
import requests

from jev_factorio import loop as loop_module
from jev_factorio.loop import AgentLoop


class ScriptedLoop(AgentLoop):
    async_decisions = True
    tick_seconds = 2

    def __init__(self, outcomes):
        self.outcomes = deque(outcomes)
        self.attempts = []

    def step(self):
        outcome = self.outcomes.popleft()
        self.attempts.append(outcome)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    async def step_async(self):
        return self.step()


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=100.0, sleeps=[])
    monkeypatch.setattr(loop_module, "time", SimpleNamespace(monotonic=lambda: clock.now))

    def sleep(delay):
        clock.sleeps.append(delay)
        clock.now += delay

    async def async_sleep(delay):
        sleep(delay)

    monkeypatch.setattr(loop_module, "_interruptible_sleep", sleep)
    monkeypatch.setattr(loop_module, "_async_interruptible_sleep", async_sleep)
    return clock


def run(controller, mode, **kwargs):
    if mode == "async":
        return asyncio.run(controller.run_async(**kwargs))
    return controller.run(**kwargs)


def request_error(kind):
    if kind == "connection":
        return requests.ConnectionError("offline")
    response = requests.Response()
    response.status_code = {"rate_limit": 429, "server": 503, "client": 400}[kind]
    return requests.HTTPError("local response", response=response)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("kind", ["connection", "rate_limit", "server"])
def test_transient_retry_preserves_completed_steps_and_owner_gate(clock, mode, kind):
    failure = request_error(kind)
    first, second = {"step": 1}, {"step": 2}
    controller = ScriptedLoop([failure, first, second])
    callbacks = []

    def after_step(owner, completed, record):
        callbacks.append((owner, completed, record))
        return True

    run(controller, mode, steps=2, duration_seconds=100, after_step=after_step)

    assert controller.attempts == [failure, first, second]
    assert callbacks == [(controller, 1, first)]
    assert clock.sleeps == [30, 2, 2]


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("kind", ["connection", "rate_limit", "server"])
def test_transient_failure_without_duration_escapes(clock, mode, kind):
    failure = request_error(kind)
    controller = ScriptedLoop([failure, {"unexpected": True}])
    callbacks = []
    with pytest.raises(requests.RequestException) as caught:
        run(controller, mode, steps=2, after_step=lambda *args: callbacks.append(args))
    assert caught.value is failure
    assert controller.attempts == [failure]
    assert callbacks == []
    assert clock.sleeps == []


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_permanent_client_failure_escapes_even_with_deadline(clock, mode):
    failure = request_error("client")
    controller = ScriptedLoop([failure, {"unexpected": True}])
    callbacks = []
    with pytest.raises(requests.HTTPError) as caught:
        run(controller, mode, steps=2, duration_seconds=100,
            after_step=lambda *args: callbacks.append(args))
    assert caught.value is failure
    assert controller.attempts == [failure]
    assert callbacks == []
    assert clock.sleeps == []


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("kind", ["connection", "rate_limit", "server"])
def test_backoff_is_capped_by_deadline_and_expiry_prevents_retry(clock, mode, kind):
    failure = request_error(kind)
    controller = ScriptedLoop([failure, {"unexpected": True}])
    callbacks = []
    run(controller, mode, steps=2, duration_seconds=12,
        after_step=lambda *args: callbacks.append(args))
    assert controller.attempts == [failure]
    assert callbacks == []
    assert clock.sleeps == [12]
    assert clock.now == 112


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_owner_callback_request_exception_escapes_without_retry(clock, mode):
    first = {"step": 1}
    controller = ScriptedLoop([first, {"unexpected": True}])
    failure = requests.ConnectionError("owner gate failed")
    callbacks = []

    def after_step(owner, completed, record):
        callbacks.append((owner, completed, record))
        raise failure

    with pytest.raises(requests.ConnectionError) as caught:
        run(controller, mode, steps=2, duration_seconds=100, after_step=after_step)
    assert caught.value is failure
    assert controller.attempts == [first]
    assert callbacks == [(controller, 1, first)]
    assert clock.sleeps == []
