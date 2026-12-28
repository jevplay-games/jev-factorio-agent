"""Clock ordering must hold even when duration totals reconcile."""
import pytest

from jev_factorio import iteration_timing as timing


class Clock:
    def __init__(self):
        self.value = [0, 0, 0]

    def set(self, index, value):
        self.value[index] = value

    def functions(self):
        return tuple(lambda i=i: self.value[i] for i in range(3))


def make_ledger(clock, ledger_class=timing.Ledger):
    return ledger_class(clock=clock[0], cpu_clock=clock[1], thread_clock=clock[2])


@pytest.mark.parametrize('index', range(3))
@pytest.mark.parametrize('transition', ['parent_child', 'child_parent', 'siblings', 'equal'])
def test_sample_order_in_nested_spans(index, transition):
    clock = Clock()
    ledger = make_ledger(clock.functions())
    clock.set(index, 10 if transition in ('parent_child', 'equal') else 0)
    with ledger.span('iteration'):
        if transition == 'parent_child':
            clock.set(index, 9)
        elif transition != 'equal':
            clock.set(index, 5)
        with ledger.span('observe'):
            clock.set(index, 15 if transition != 'equal' else 10)
        if transition == 'siblings':
            clock.set(index, 14)
            with ledger.span('record'):
                clock.set(index, 17)
        elif transition == 'child_parent':
            clock.set(index, 14)
        elif transition != 'equal':
            clock.set(index, 20)
    value = ledger.snapshot(1, 'returned')
    assert value['partition_complete'] is (transition == 'equal')
    if transition != 'equal':
        assert value['totals_ns'] is None and value['phases'] == {}


@pytest.mark.parametrize('index', range(3))
@pytest.mark.parametrize('transition', ['between_sleeps', 'next_step', 'equal'])
def test_gap_order_keeps_step_and_operation_results(monkeypatch, index, transition):
    clock = Clock()
    monkeypatch.setattr(timing, 'Ledger', lambda: make_ledger(clock.functions()))

    class Loop:
        profile_latency = True

        @timing.profiled_iteration
        def step(self):
            return timing.previous_timing(self)

    loop = Loop()
    assert loop.step() is None
    clock.set(index, 10)
    assert timing.loop_sleep(loop, 0, lambda: clock.set(index, 20) or 'slept') == 'slept'
    clock.set(index, 19 if transition == 'between_sleeps' else 20)
    assert timing.loop_sleep(loop, 0, lambda: clock.set(index, 21) or 'again') == 'again'
    clock.set(index, 20 if transition == 'next_step' else 21)
    previous = loop.step()
    timing.validate_timing(previous)
    assert previous['partition_complete'] and previous['totals_ns'] is not None
    assert previous['gap']['complete'] is (transition == 'equal')
    if transition != 'equal':
        assert all(previous['gap'][key] is None for key in
                   ('total_ns', 'intentional_sleep_ns', 'other_gap_ns'))


def test_regression_does_not_replace_operation_exception(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(timing, 'Ledger', lambda: make_ledger(clock.functions()))
    error = RuntimeError('operation')

    class Loop:
        profile_latency = True

        @timing.profiled_iteration
        def step(self):
            clock.set(0, 10)
            with timing.span('observe'):
                clock.set(0, 20)
            clock.set(0, 19)
            raise error

    loop = Loop()
    with pytest.raises(RuntimeError) as caught:
        loop.step()
    assert caught.value is error
    assert loop._timing_pending['summary']['totals_ns'] is None


def test_sleep_regression_does_not_replace_exception(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(timing, 'Ledger', lambda: make_ledger(clock.functions()))

    class Loop:
        profile_latency = True

        @timing.profiled_iteration
        def step(self):
            return timing.previous_timing(self)

    loop = Loop()
    loop.step()
    clock.set(0, 10)
    timing.loop_sleep(loop, 0, lambda: clock.set(0, 20))
    clock.set(0, 19)
    error = RuntimeError('sleep')

    def fail():
        clock.set(0, 21)
        raise error

    with pytest.raises(RuntimeError) as caught:
        timing.loop_sleep(loop, 0, fail)
    assert caught.value is error
    previous = loop.step()
    assert previous['partition_complete'] and not previous['gap']['complete']
    assert previous['gap']['sleep_failed'] == 1

@pytest.mark.parametrize('index', range(3))
def test_iteration_and_sleep_regressions_stay_independently_unknown(monkeypatch, index):
    clock = Clock()
    monkeypatch.setattr(timing, 'Ledger', lambda: make_ledger(clock.functions()))

    class Loop:
        profile_latency = True

        @timing.profiled_iteration
        def step(self, regress=False):
            if regress:
                clock.set(index, 10)
                with timing.span('observe'):
                    clock.set(index, 20)
                clock.set(index, 19)
            return timing.previous_timing(self)

    loop = Loop()
    loop.step(regress=True)
    clock.set(index, 30)
    timing.loop_sleep(loop, 0, lambda: clock.set(index, 31))
    first = loop.step()
    timing.validate_timing(first)
    assert not first['partition_complete']
    assert first['gap']['complete']
    assert first['gap']['total_ns'][timing.CLOCKS[index]] == 12
    clock.set(index, 32)
    timing.loop_sleep(loop, 0, lambda: clock.set(index, 40))
    clock.set(index, 39)
    timing.loop_sleep(loop, 0, lambda: clock.set(index, 41))
    report = loop.step()
    timing.validate_timing(report)
    assert report['partition_complete']
    assert not report['gap']['complete']
    assert report['gap']['sleep_calls'] == 2
