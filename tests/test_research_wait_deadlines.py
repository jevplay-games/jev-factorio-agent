"""Refill wakeups remain separate from native progress verification."""
from types import SimpleNamespace
import asyncio

import pytest

from jev_factorio.planning.ready_work import ReadyWorkPlanner
from jev_factorio.planning.scheduling import poll_delay, research_schedule
from jev_factorio.loop import AgentLoop
from test_deadline_scheduling import scenario


@pytest.fixture
def deadline_case(monkeypatch):
    state, data = scenario(available=12, energy=80)
    data.technologies['study']['ingredients'].append({'name': 'green', 'amount': 1})
    state.factory['entities']['utility:lab']['input']['green'] = 18
    monkeypatch.setattr('jev_factorio.planning.scheduling._refill_ticks',
                        lambda snapshot, catalog, item, amount, ledger: 300)
    return state, data


def make_wait(state, data, threshold=0.5, timeout=3600):
    return ReadyWorkPlanner(data, state, 'rocket_launch')._wait(
        'research_progress', 'study', threshold, timeout=timeout, identity='study:epoch')


def loop_for(state, wait, base=0.1, dispatch='returned'):
    memory = SimpleNamespace(status='running', last_tick=state.tick,
        pending={'dispatch': dispatch, 'action': 'factory_wait'}, active_plan=wait.to_dict())
    return SimpleNamespace(tick_seconds=base, factory_scheduling='ready-work', memory=memory)


@pytest.mark.parametrize('remaining', [60, 1])
@pytest.mark.parametrize('async_mode', [False, True])
def test_loop_sleeps_before_future_refill_with_default_interval(
        deadline_case, monkeypatch, remaining, async_mode):
    state, data = deadline_case
    wait = make_wait(state, data)
    assert wait.materials['scheduling']['next_check_tick'] == state.tick + 60
    loop = AgentLoop(None, jev=object())
    loop.factory_scheduling = 'ready-work'
    loop.memory = loop_for(state, wait).memory
    loop.memory.last_tick = state.tick + 60 - remaining
    sleeps = []
    loop.step = lambda: {}
    if async_mode:
        loop.async_decisions = True
        async def step_async():
            return {}
        async def sleep(delay):
            sleeps.append(delay)
        loop.step_async = step_async
        monkeypatch.setattr('jev_factorio.loop._async_interruptible_sleep', sleep)
        asyncio.run(loop.run_async(steps=2))
    else:
        monkeypatch.setattr('jev_factorio.loop.loop_sleep',
                            lambda loop, delay, sleep: sleeps.append(delay))
        loop.run(steps=2)
    assert sleeps == pytest.approx([remaining / 240] * 2)


@pytest.mark.parametrize(('threshold', 'expected'), [(0.5, 0.5), (0.01, 120 / 8000)])
def test_earliest_refill_bounds_observation_even_with_larger_progress_threshold(
        deadline_case, threshold, expected):
    state, data = deadline_case
    rows = research_schedule(state, data)
    assert [(r['item'], r['deadline_tick'] - state.tick) for r in rows] == [('red', 60), ('green', 540)]
    wait = make_wait(state, data, threshold=threshold)
    step = wait.steps[0]
    assert step.threshold == pytest.approx(expected) and step.timeout_ticks == 3600
    assert wait.materials['scheduling']['next_check_tick'] == state.tick + 60
    loop = loop_for(state, wait)
    assert poll_delay(loop) == pytest.approx(60 / 240)
    state.tick += 60
    loop.memory.last_tick = state.tick
    assert poll_delay(loop) == loop.tick_seconds
    assert not step.satisfied(state)
    state.tick += 100000
    assert not step.satisfied(state)
    state.factory['research_progress'] = step.threshold
    assert step.satisfied(state)


def test_due_refill_keeps_ordinary_polling_even_with_later_deadline(deadline_case):
    state, data = deadline_case
    state.factory['entities']['utility:lab']['input']['red'] = 5
    rows = research_schedule(state, data)
    assert rows[0]['due'] and rows[0]['deadline_tick'] == state.tick
    assert rows[1]['deadline_tick'] > state.tick
    wait = make_wait(state, data)
    assert wait.materials['scheduling']['next_check_tick'] == state.tick
    assert poll_delay(loop_for(state, wait)) == 0.1
    state.tick += 5000
    assert not wait.steps[0].satisfied(state)


def test_fully_stocked_ignores_refill_deadline_and_keeps_heartbeat(deadline_case):
    state, data = deadline_case
    state.factory['entities']['utility:lab']['input'].update(red=100, green=100)
    assert all(row['amount'] == 0 for row in research_schedule(state, data))
    wait = make_wait(state, data, threshold=0.01, timeout=3600)
    assert wait.materials['scheduling']['next_check_tick'] == state.tick + 1800
    assert wait.steps[0].threshold == pytest.approx(1800 / 8000)
    assert poll_delay(loop_for(state, wait)) == pytest.approx(7.5)
    assert poll_delay(loop_for(state, wait, dispatch='ambiguous')) == 0.1
    assert poll_delay(loop_for(state, wait, base=0)) == 0
    state.tick += 1800
    assert not wait.steps[0].satisfied(state)
