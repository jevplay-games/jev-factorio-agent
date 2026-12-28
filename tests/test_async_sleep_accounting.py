"""Async waits retain known counts without measuring cross-thread gaps."""
import asyncio
import json
import math
import sys
import threading
from types import SimpleNamespace

import pytest
import requests

import jev_factorio.iteration_timing as timing
import jev_factorio.loop as loop_module
import jev_factorio.planning.scheduling as scheduling
from jev_factorio.setup_timing import SetupTiming


class Controller(loop_module.AgentLoop):
    async_decisions = True
    profile_latency = True
    tick_seconds = 2
    terminal = False

    def __init__(self, outcomes=()):
        self.outcomes = iter(outcomes)
        self.previous = []

    @timing.profiled_iteration
    def step(self):
        self.previous.append(timing.previous_timing(self))
        outcome = next(self.outcomes, None)
        if isinstance(outcome, BaseException):
            raise outcome
        if outcome == 'terminal':
            self.terminal = True
        return {'outcome': outcome}

    async def step_async(self):
        return await asyncio.to_thread(self.step)


def check_gap(value, calls, failed, requested):
    timing.validate_timing(value)
    gap = value['gap']
    assert (gap['sleep_calls'], gap['sleep_failed'], gap['requested_sleep_ns']) == (
        calls, failed, requested)
    assert gap['complete'] is False
    assert all(gap[key] is None for key in ('total_ns', 'intentional_sleep_ns', 'other_gap_ns'))


def final(loop):
    capture = SetupTiming(None)
    capture.capture_final_iteration(loop)
    assert capture.valid and capture.final_iteration is not None
    return capture.final_iteration


async def cancel_and_check(task, caught):
    assert task.cancel('interrupted')
    with pytest.raises(asyncio.CancelledError) as exc_info:
        await task
    assert task.cancelled()
    assert caught and isinstance(caught[0], asyncio.CancelledError)
    # Python 3.10 may discard the message while propagating it to the awaiter.
    if sys.version_info >= (3, 11):
        assert exc_info.value.args == ('interrupted',)


async def run_with_cancellation_check(loop, steps, caught):
    try:
        await loop.run_async(steps=steps)
    except asyncio.CancelledError as exc:
        assert caught and exc is caught[0]
        assert exc.args == ('interrupted',)
        raise


@pytest.fixture
def controlled(monkeypatch):
    # The only clocks used by the ledger belong to the worker that creates it.
    original = timing.Ledger
    violations = []
    def ledger():
        owner = threading.get_ident()
        def clock():
            if threading.get_ident() != owner:
                violations.append(True)
            return 100
        return original(clock=clock, cpu_clock=clock, thread_clock=clock)
    monkeypatch.setattr(timing, 'Ledger', ledger)
    monkeypatch.setattr(scheduling, 'poll_delay', lambda loop: 3)
    waits = []
    async def sleep(delay):
        waits.append(delay)
    monkeypatch.setattr(loop_module, '_async_interruptible_sleep', sleep)
    yield waits
    assert not violations


def test_steps_and_final_capture_use_actual_recovery_delay(controlled):
    loop = Controller()
    loop.persistent_recovery_wait_seconds = lambda: 5
    asyncio.run(loop.run_async(steps=2))
    assert controlled == [5, 5]
    assert loop.previous[0] is None
    check_gap(loop.previous[1], 1, 0, 5_000_000_000)
    check_gap(final(loop), 1, 0, 5_000_000_000)


def test_cancelled_sleep_records_failure_and_propagates(controlled, monkeypatch):
    loop = Controller()
    async def scenario():
        entered = asyncio.Event()
        caught = []
        async def sleep(delay):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as exc:
                caught.append(exc)
                raise
        monkeypatch.setattr(loop_module, '_async_interruptible_sleep', sleep)
        task = asyncio.create_task(run_with_cancellation_check(loop, 2, caught))
        await entered.wait()
        await cancel_and_check(task, caught)
    asyncio.run(scenario())
    check_gap(final(loop), 1, 1, 3_000_000_000)


@pytest.mark.parametrize('terminal', [True, False])
def test_terminal_and_owner_gate_exit_without_sleep(controlled, terminal):
    loop = Controller(['terminal'] if terminal else [])
    if terminal:
        asyncio.run(loop.run_async(until_complete=True))
    else:
        asyncio.run(loop.run_async(steps=2, after_step=lambda *args: False))
    assert controlled == []
    check_gap(final(loop), 0, 0, 0)


def test_retry_uses_deadline_clipped_delay_and_failed_iteration(controlled, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(loop_module, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    async def sleep(delay):
        controlled.append(delay)
        now[0] += delay
    monkeypatch.setattr(loop_module, '_async_interruptible_sleep', sleep)
    loop = Controller([requests.ConnectionError('transient')])
    asyncio.run(loop.run_async(steps=2, duration_seconds=7))
    assert controlled == [7]
    value = final(loop)
    assert value['status'] == 'error'
    check_gap(value, 1, 0, 7_000_000_000)


def test_retry_sleep_is_attached_to_failed_iteration(controlled, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(loop_module, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    async def sleep(delay):
        controlled.append(delay)
        now[0] += delay
    monkeypatch.setattr(loop_module, '_async_interruptible_sleep', sleep)
    loop = Controller([requests.ConnectionError('transient'), None])
    asyncio.run(loop.run_async(steps=1, duration_seconds=40))
    assert controlled == [30, 3]
    assert loop.previous[1]['status'] == 'error'
    check_gap(loop.previous[1], 1, 0, 30_000_000_000)
    check_gap(final(loop), 1, 0, 3_000_000_000)


def test_disabled_profiling_adds_no_timing_state(controlled):
    loop = Controller()
    loop.profile_latency = False
    asyncio.run(loop.run_async(steps=2))
    assert controlled == [3, 3]
    assert not hasattr(loop, '_timing_pending')
    assert not hasattr(loop, '_timing_index')


def test_disabling_profiling_does_not_change_previous_iteration(controlled):
    loop = Controller()
    async def scenario():
        await loop.run_async(steps=1)
        before = final(loop)
        loop.profile_latency = False
        await loop.run_async(steps=1)
        assert final(loop) == before
    asyncio.run(scenario())
    check_gap(final(loop), 1, 0, 3_000_000_000)


@pytest.mark.parametrize('profile', [True, False])
@pytest.mark.parametrize('exit_mode', ['zero_steps', 'terminal', 'step_terminal', 'owner_gate'])
def test_oversized_tick_allows_no_wait_exits(controlled, profile, exit_mode):
    loop = Controller(['terminal'] if exit_mode == 'step_terminal' else [])
    loop.profile_latency = profile
    loop.tick_seconds = 10_000_000_000
    if exit_mode == 'zero_steps':
        asyncio.run(loop.run_async(steps=0))
    elif exit_mode == 'terminal':
        loop.terminal = True
        asyncio.run(loop.run_async(until_complete=True))
    elif exit_mode == 'step_terminal':
        asyncio.run(loop.run_async(until_complete=True))
    else:
        asyncio.run(loop.run_async(steps=2, after_step=lambda *args: False))
    assert not controlled
    assert len(loop.previous) == (exit_mode in ('step_terminal', 'owner_gate'))


@pytest.mark.parametrize('profile', [True, False])
def test_oversized_tick_uses_deadline_clipped_wait(controlled, monkeypatch, profile):
    now = [100.0]
    monkeypatch.setattr(loop_module, 'time', SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(scheduling, 'poll_delay', lambda loop: loop.tick_seconds)
    async def sleep(delay):
        controlled.append(delay)
        now[0] += delay
    monkeypatch.setattr(loop_module, '_async_interruptible_sleep', sleep)
    loop = Controller()
    loop.profile_latency = profile
    loop.tick_seconds = 10_000_000_000
    asyncio.run(loop.run_async(steps=2, duration_seconds=1))
    assert len(loop.previous) == 1
    assert controlled == [1]
    if profile:
        check_gap(final(loop), 1, 0, 1_000_000_000)


@pytest.mark.parametrize('profile, scheduling_mode', [
    (True, 'serial'), (False, 'serial'), (False, 'ready-work'),
])
def test_oversized_tick_remains_cancellable(monkeypatch, profile, scheduling_mode):
    loop = Controller()
    loop.profile_latency = profile
    loop.factory_scheduling = scheduling_mode
    loop.tick_seconds = 10_000_000_000
    slices = []
    caught = []

    async def sleep(delay):
        slices.append(delay)
        asyncio.current_task().cancel('interrupted')
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError as exc:
            caught.append(exc)
            raise

    monkeypatch.setattr(loop_module, 'asyncio', SimpleNamespace(sleep=sleep))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run_with_cancellation_check(loop, 1, caught))
    assert slices == [60.0]
    assert loop.previous == [None]
    if profile or scheduling_mode == 'ready-work':
        check_gap(final(loop), 1, 1, None)
    else:
        assert getattr(loop, '_timing_pending', None) is None


@pytest.mark.parametrize('delay', [10_000_000_000, sys.float_info.max])
def test_oversized_recovery_wait_preserves_affected_iteration(controlled, delay):
    loop = Controller()
    waits = iter([delay, 0])
    loop.persistent_recovery_wait_seconds = lambda: next(waits)
    asyncio.run(loop.run_async(steps=2))
    assert controlled == [delay, 3]
    assert loop.previous[0] is None
    check_gap(loop.previous[1], 1, 0, None)
    check_gap(final(loop), 1, 0, 3_000_000_000)


def test_accumulated_sleep_overflow_keeps_wait(controlled):
    loop = Controller()

    def after_step(loop, completed, record):
        loop._timing_pending['requested_sleep_ns'] = 2**63 - 1
        return True

    asyncio.run(loop.run_async(steps=2, after_step=after_step))
    assert controlled == [3, 3]
    assert loop.previous[0] is None
    check_gap(loop.previous[1], 1, 0, None)
    check_gap(final(loop), 1, 0, 3_000_000_000)


def test_unknown_requested_total_survives_later_sync_sleep(controlled):
    loop = Controller()
    loop.persistent_recovery_wait_seconds = lambda: 10_000_000_000
    asyncio.run(loop.run_async(steps=1))
    timing.loop_sleep(loop, 1, lambda: None)
    value = json.loads(json.dumps(final(loop)))
    check_gap(value, 2, 0, None)
    for invalid in (-1, 2**63, True, 'unknown'):
        value['gap']['requested_sleep_ns'] = invalid
        with pytest.raises(ValueError):
            timing.validate_timing(value)


def test_cancelled_sleep_at_largest_representable_float_delay(controlled, monkeypatch):
    delay = math.nextafter(2**63 / 1e9, 0.0)
    assert round(delay * 1e9) <= 2**63 - 1
    assert round(math.nextafter(delay, math.inf) * 1e9) > 2**63 - 1
    loop = Controller()
    loop.tick_seconds = delay
    monkeypatch.setattr(scheduling, 'poll_delay', lambda loop: delay)
    async def scenario():
        entered = asyncio.Event()
        caught = []
        async def sleep(value):
            assert value == delay
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError as exc:
                caught.append(exc)
                raise
        monkeypatch.setattr(loop_module, '_async_interruptible_sleep', sleep)
        task = asyncio.create_task(run_with_cancellation_check(loop, 1, caught))
        await entered.wait()
        await cancel_and_check(task, caught)
    asyncio.run(scenario())
    check_gap(final(loop), 1, 1, round(delay * 1e9))
