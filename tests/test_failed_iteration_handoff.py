"""Failed decorated steps are published exactly once, on the next step."""
import json

import pytest

from jev_factorio import iteration_timing as timing


@pytest.fixture
def controller(monkeypatch):
    values = [0, 0, 0]
    clocks = tuple(lambda i=i: values[i] for i in range(3))
    original = timing.Ledger
    monkeypatch.setattr(timing, 'Ledger', lambda: original(
        clock=clocks[0], cpu_clock=clocks[1], thread_clock=clocks[2]))

    def advance(wall, cpu, thread):
        for i, amount in enumerate((wall, cpu, thread)):
            values[i] += amount

    class Controller:
        profile_latency = True

        def __init__(self):
            self.seen = []

        @timing.profiled_iteration
        def step(self, error=None):
            assert timing._CURRENT.get() is not None
            self.seen.append(timing.previous_timing(self))
            advance(1, 1, 1)
            with timing.span('observe'):
                advance(2, 1, 1)
                timing.native_io('native_command', lambda: advance(3, 2, 1))

                def second_command():
                    advance(4, 1, 1)
                    if error is not None:
                        raise error

                timing.native_io('native_command', second_command)
                advance(5, 2, 1)
            advance(1, 1, 1)
            return self.seen[-1]

    return Controller(), advance


def assert_sample(sample, index, failed):
    assert timing.validate_timing(sample) == sample
    assert sample['iteration_index'] == index
    assert sample['status'] == ('error' if failed else 'returned')
    assert sample['partition_complete'] is True
    assert sample['native_io']['command_calls'] == 2
    assert sample['native_io']['batch_calls'] == 0
    assert sample['native_io']['failed_calls'] == int(failed)
    assert set(sample['phases']) == {'iteration', 'observe', 'native_command'}
    expected = {
        'iteration': (1, int(failed), (10, 5, 4) if failed else (16, 8, 6),
                      (1, 1, 1) if failed else (2, 2, 2)),
        'observe': (1, int(failed), (9, 4, 3) if failed else (14, 6, 4),
                    (2, 1, 1) if failed else (7, 3, 2)),
        'native_command': (2, int(failed), (7, 3, 2), (7, 3, 2)),
    }
    for name, (calls, failures, inclusive, exclusive) in expected.items():
        row = sample['phases'][name]
        assert (row['calls'], row['failed']) == (calls, failures)
        for clock, inc, exc in zip(timing.CLOCKS, inclusive, exclusive):
            assert row[clock + '_inclusive_ns'] == inc
            assert row[clock + '_exclusive_ns'] == exc
    assert sample['totals_ns'] == dict(zip(
        timing.CLOCKS, (10, 5, 4) if failed else (16, 8, 6)))
    assert 'private exception text' not in json.dumps(sample)


def test_failed_iteration_then_two_successes(controller):
    loop, advance = controller
    error = RuntimeError('private exception text')
    with pytest.raises(RuntimeError) as caught:
        loop.step(error)
    assert caught.value is error
    assert timing._CURRENT.get() is None
    assert loop.seen == [None]

    advance(2, 1, 0)
    failed = loop.step()
    assert timing._CURRENT.get() is None
    assert_sample(failed, 1, True)
    assert failed['gap']['total_ns'] == {'wall': 2, 'process_cpu': 1, 'thread_cpu': 0}
    successful = loop.step()
    assert timing._CURRENT.get() is None
    assert_sample(successful, 2, False)
    assert successful['gap']['total_ns'] == dict.fromkeys(timing.CLOCKS, 0)


def test_consecutive_failures_with_sleep_then_two_successes(controller):
    loop, advance = controller
    first = ValueError('private exception text first')
    second = LookupError('private exception text second')
    with pytest.raises(ValueError) as caught:
        loop.step(first)
    assert caught.value is first
    assert timing._CURRENT.get() is None
    advance(2, 1, 0)
    assert timing.loop_sleep(loop, 20e-9, lambda: advance(20, 2, 1)) is None
    advance(3, 1, 1)
    with pytest.raises(LookupError) as caught:
        loop.step(second)
    assert caught.value is second
    assert timing._CURRENT.get() is None
    first_sample = loop.seen[-1]
    assert_sample(first_sample, 1, True)
    assert first_sample['gap'] == {
        'complete': True,
        'total_ns': {'wall': 25, 'process_cpu': 4, 'thread_cpu': 2},
        'intentional_sleep_ns': {'wall': 20, 'process_cpu': 2, 'thread_cpu': 1},
        'other_gap_ns': {'wall': 5, 'process_cpu': 2, 'thread_cpu': 1},
        'sleep_calls': 1, 'sleep_failed': 0, 'requested_sleep_ns': 20,
        'scope': 'previous_decorated_step_end_to_current_decorated_step_start',
    }
    second_sample = loop.step()
    assert timing._CURRENT.get() is None
    assert_sample(second_sample, 2, True)
    assert second_sample['gap']['sleep_calls'] == 0
    successful = loop.step()
    assert timing._CURRENT.get() is None
    assert_sample(successful, 3, False)
    assert successful['gap']['sleep_calls'] == 0
