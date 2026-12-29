"""Thread lifetime reuse must not make timing evidence look complete."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest

import jev_factorio.iteration_timing as timing


class Clock:
    def __init__(self):
        self.values = [0, 0, 0]

    def advance(self, wall, cpu=0, thread=0):
        self.values = [a + b for a, b in zip(self.values, (wall, cpu, thread))]

    @property
    def clocks(self):
        return tuple(lambda i=i: self.values[i] for i in range(3))


def install_thread(monkeypatch, ident, lifetime):
    monkeypatch.setattr(timing.threading, 'get_ident', lambda: ident)
    monkeypatch.setattr(timing.threading, 'current_thread', lambda: lifetime)


def ledger(clock):
    return timing.Ledger(clock=clock.clocks[0], cpu_clock=clock.clocks[1],
                         thread_clock=clock.clocks[2])


def test_ledger_span_detects_reused_numeric_id(monkeypatch):
    owner, replacement = object(), object()
    install_thread(monkeypatch, 41, owner)
    c = Clock()
    value = ledger(c)
    with value.span('iteration'):
        c.advance(5, 2, 1)
        install_thread(monkeypatch, 41, replacement)
    assert not value.snapshot(1, 'returned')['partition_complete']


def make_loop(monkeypatch):
    c = Clock()
    real_ledger = timing.Ledger
    monkeypatch.setattr(timing, 'Ledger', lambda: real_ledger(
        clock=c.clocks[0], cpu_clock=c.clocks[1], thread_clock=c.clocks[2]))

    class Loop:
        factory_scheduling = 'ready-work'

        @timing.profiled_iteration
        def step(self):
            c.advance(5, 2, 1)
            return 'step-result'

    return Loop(), c


def test_next_iteration_gap_detects_reused_numeric_id_and_stays_private(monkeypatch):
    first, second = object(), object()
    install_thread(monkeypatch, 8, first)
    loop, _ = make_loop(monkeypatch)
    assert loop.step() == 'step-result'
    install_thread(monkeypatch, 8, second)
    result = loop.step()
    assert result == 'step-result'
    previous = timing.previous_timing(loop)
    assert previous['gap']['complete'] is False
    assert 'thread_identity' not in json.dumps(previous)


def test_sleep_detects_lifetime_change_and_preserves_result_or_exception(monkeypatch):
    owner, replacement = object(), object()
    install_thread(monkeypatch, 9, owner)
    loop, c = make_loop(monkeypatch)
    loop.step()

    def operation():
        install_thread(monkeypatch, 9, replacement)
        c.advance(4, 1, 1)
        return 'unchanged'

    assert timing.loop_sleep(loop, 0.1, operation) == 'unchanged'
    assert loop._timing_pending['sleep_valid'] is False
    err = KeyboardInterrupt('original')
    with pytest.raises(KeyboardInterrupt) as caught:
        timing.loop_sleep(loop, 0.1, lambda: (_ for _ in ()).throw(err))
    assert caught.value is err


def test_same_thread_lifetime_keeps_partition_and_gap_complete(monkeypatch):
    lifetime = object()
    install_thread(monkeypatch, 12, lifetime)
    loop, c = make_loop(monkeypatch)
    loop.step()
    assert loop.step() == 'step-result'
    previous = timing.previous_timing(loop)
    assert previous['partition_complete']
    assert previous['gap']['complete']


def in_fresh_worker(operation):
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(operation).result()


@pytest.fixture
def cached_thread(monkeypatch):
    # Simulate a cached DummyThread without changing the executor's threading API.
    dummy = object()
    monkeypatch.setattr(timing, 'threading', SimpleNamespace(
        get_ident=lambda: 41, current_thread=lambda: dummy))


def test_cached_thread_cannot_continue_ledger(cached_thread):
    c = Clock()
    value = in_fresh_worker(lambda: ledger(c))
    c.advance(5, 2, 1)
    assert in_fresh_worker(value.read) is None
    assert not value.valid


def test_cached_thread_cannot_complete_gap(cached_thread, monkeypatch):
    loop, c = make_loop(monkeypatch)
    in_fresh_worker(loop.step)
    c.advance(5, 2, 1)
    assert in_fresh_worker(loop.step) == 'step-result'
    gap = timing.previous_timing(loop)['gap']
    assert not gap['complete']
    assert gap['total_ns'] is None


def test_cached_thread_cannot_measure_sleep(cached_thread, monkeypatch):
    loop, c = make_loop(monkeypatch)
    in_fresh_worker(loop.step)
    c.advance(5, 2, 1)
    result = in_fresh_worker(lambda: timing.loop_sleep(loop, 0.1, lambda: 'slept'))
    assert result == 'slept'
    assert not loop._timing_pending['sleep_valid']
