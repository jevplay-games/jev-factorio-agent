"""Exercise recovery pacing between successful async decisions."""
import asyncio
from types import SimpleNamespace

import pytest

from jev_factorio import loop as loop_module


class ScriptedController(loop_module.AgentLoop):
    async_decisions = True
    tick_seconds = 2.0
    terminal = False

    def __init__(self):
        self.decisions = []
        self.wait_queries = 0

    async def step_async(self):
        record = {"decision": len(self.decisions) + 1}
        self.decisions.append(record)
        return record

    def persistent_recovery_wait_seconds(self):
        self.wait_queries += 1
        return 130.0


class ControlledSleep:
    def __init__(self):
        self.now = 0.0
        self.entered = asyncio.Queue()
        self.release = asyncio.Queue()
        self.delays = []

    async def sleep(self, delay):
        self.delays.append(delay)
        await self.entered.put(delay)
        await self.release.get()
        self.now += delay


def install_clock(monkeypatch):
    clock = ControlledSleep()
    # Replace the module's clock, not the event loop's own monotonic clock.
    monkeypatch.setattr(loop_module, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(loop_module.asyncio, "sleep", clock.sleep)
    return clock


def test_cancellation_in_later_recovery_slice_yields_and_stops(monkeypatch):
    async def scenario():
        clock = install_clock(monkeypatch)
        controller = ScriptedController()
        gates = []

        def owner_gate(owner, completed, record):
            gates.append((owner, completed, record))
            return True

        task = asyncio.create_task(controller.run_async(steps=3, after_step=owner_gate))
        assert await asyncio.wait_for(clock.entered.get(), 1) == 60.0
        assert controller.decisions == [{"decision": 1}]
        clock.release.put_nowait(None)
        assert await asyncio.wait_for(clock.entered.get(), 1) == 60.0

        independent_ran = asyncio.Event()

        async def independent():
            independent_ran.set()

        await asyncio.wait_for(asyncio.create_task(independent()), 1)
        assert independent_ran.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert clock.now == 60.0
        assert clock.delays == [60.0, 60.0]
        assert controller.decisions == [{"decision": 1}]
        assert controller.wait_queries == 1
        assert gates == [(controller, 1, {"decision": 1})]

    asyncio.run(scenario())


def test_uninterrupted_recovery_wait_exceeds_poll_interval(monkeypatch):
    async def scenario():
        clock = install_clock(monkeypatch)
        controller = ScriptedController()
        gates = []

        def owner_gate(owner, completed, record):
            gates.append((completed, record, clock.now))
            return completed < 2

        task = asyncio.create_task(controller.run_async(steps=3, after_step=owner_gate))
        for delay in (60.0, 60.0, 10.0):
            assert await asyncio.wait_for(clock.entered.get(), 1) == delay
            assert len(controller.decisions) == 1
            clock.release.put_nowait(None)
        await asyncio.wait_for(task, 1)
        assert clock.now == 130.0
        assert clock.delays == [60.0, 60.0, 10.0]
        assert controller.decisions == [{"decision": 1}, {"decision": 2}]
        assert gates == [(1, {"decision": 1}, 0.0), (2, {"decision": 2}, 130.0)]
        assert controller.wait_queries == 2

    asyncio.run(scenario())


def test_duration_deadline_truncates_recovery_wait(monkeypatch):
    async def scenario():
        clock = install_clock(monkeypatch)
        controller = ScriptedController()
        gates = []

        def owner_gate(owner, completed, record):
            gates.append((completed, record))
            return True

        task = asyncio.create_task(controller.run_async(
            steps=None, duration_seconds=95.0, after_step=owner_gate))
        for delay in (60.0, 35.0):
            assert await asyncio.wait_for(clock.entered.get(), 1) == delay
            clock.release.put_nowait(None)
        await asyncio.wait_for(task, 1)
        assert clock.now == 95.0
        assert clock.delays == [60.0, 35.0]
        assert controller.decisions == [{"decision": 1}]
        assert controller.wait_queries == 1
        assert gates == [(1, {"decision": 1})]

    asyncio.run(scenario())
