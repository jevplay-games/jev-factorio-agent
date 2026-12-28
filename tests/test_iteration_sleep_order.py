"""Chronology of the clocks across the gap between decorated steps."""
import pytest

from jev_factorio import iteration_timing as timing


@pytest.fixture
def setup(monkeypatch):
    values = [100, 100, 100]
    clocks = tuple(lambda i=i: values[i] for i in range(3))
    original = timing.Ledger
    monkeypatch.setattr(timing, 'Ledger', lambda: original(
        clock=clocks[0], cpu_clock=clocks[1], thread_clock=clocks[2]))

    class Loop:
        profile_latency = True

        @timing.profiled_iteration
        def step(self):
            return timing.previous_timing(self)

    return Loop(), values


def set_time(values, timestamp, clock=None):
    values[:] = [timestamp] * 3 if clock is None else [
        timestamp if i == clock else values[i] for i in range(3)]


def assert_gap(report, complete, calls, failed, requested):
    assert timing.validate_timing(report) == report
    gap = report['gap']
    assert (gap['complete'], gap['sleep_calls'], gap['sleep_failed'],
            gap['requested_sleep_ns']) == (complete, calls, failed, requested)
    if not complete:
        assert all(gap[key] is None for key in
                   ('total_ns', 'intentional_sleep_ns', 'other_gap_ns'))
    return gap


@pytest.mark.parametrize('clock', range(3))
@pytest.mark.parametrize('failure', [False, True])
def test_overlapping_sleeps_invalidate_gap_and_preserve_operation(setup, clock, failure):
    loop, values = setup
    loop.step()
    set_time(values, 200)
    assert timing.loop_sleep(loop, 1e-9, lambda: set_time(values, 210)) is None
    set_time(values, 205, clock)
    error = RuntimeError('sleep failed')

    def operation():
        set_time(values, 215)
        if failure:
            raise error
        return 'result'

    if failure:
        with pytest.raises(RuntimeError) as caught:
            timing.loop_sleep(loop, 2e-9, operation)
        assert caught.value is error
    else:
        assert timing.loop_sleep(loop, 2e-9, operation) == 'result'
    set_time(values, 1000)
    assert_gap(loop.step(), False, 2, int(failure), 3)


@pytest.mark.parametrize('clock', range(3))
def test_next_step_before_sleep_end_invalidates_gap(setup, clock):
    loop, values = setup
    loop.step()
    set_time(values, 200)
    timing.loop_sleep(loop, 1e-9, lambda: set_time(values, 210))
    set_time(values, 1000)
    set_time(values, 205, clock)
    assert_gap(loop.step(), False, 1, 0, 1)


def test_equal_boundaries_and_normal_consecutive_steps(setup):
    loop, values = setup
    assert loop.step() is None
    timing.loop_sleep(loop, 1e-9, lambda: set_time(values, 110))
    timing.loop_sleep(loop, 2e-9, lambda: set_time(values, 120))
    gap = assert_gap(loop.step(), True, 2, 0, 3)
    assert gap['total_ns'] == dict.fromkeys(timing.CLOCKS, 20)
    assert gap['intentional_sleep_ns'] == dict.fromkeys(timing.CLOCKS, 20)
    set_time(values, 130)
    gap = assert_gap(loop.step(), True, 0, 0, 0)
    assert gap['other_gap_ns'] == dict.fromkeys(timing.CLOCKS, 10)
