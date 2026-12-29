"""Outcome and sleep evidence must agree before entering offline reports."""
import json

import pytest

from jev_factorio import iteration_timing as timing
from jev_factorio.latency_report import analyze
from jev_factorio.setup_timing import SetupTiming


@pytest.fixture
def loop(monkeypatch):
    values = [0, 0, 0]
    clocks = tuple(lambda i=i: values[i] for i in range(3))
    original = timing.Ledger
    monkeypatch.setattr(timing, 'Ledger', lambda: original(
        clock=clocks[0], cpu_clock=clocks[1], thread_clock=clocks[2]))

    class Loop:
        profile_latency = True

        def advance(self):
            for i, amount in enumerate((10, 4, 2)):
                values[i] += amount

        @timing.profiled_iteration
        def step(self, outcome='returned'):
            with timing.span('observe'):
                self.advance()
                if outcome in ('caught', 'error'):
                    try:
                        def fail():
                            self.advance()
                            raise RuntimeError('fixture')
                        timing.native_io('native_command', fail)
                    except RuntimeError:
                        if outcome == 'error':
                            raise
            return 'ok'

    return Loop()


def report(tmp_path, value):
    path = tmp_path / 'timing.jsonl'
    path.write_text(json.dumps({'previous_iteration_timing': value}) + '\n')
    return analyze(path)


def finished(loop, outcome='returned'):
    if outcome == 'error':
        with pytest.raises(RuntimeError, match='fixture'):
            loop.step(outcome)
    else:
        assert loop.step(outcome) == 'ok'
    loop.step()
    return timing.previous_timing(loop)


@pytest.mark.parametrize('outcome', ['returned', 'caught', 'error'])
def test_real_outcomes_are_readable(loop, tmp_path, outcome):
    value = finished(loop, outcome)
    assert value['phases']['iteration']['failed'] == (outcome == 'error')
    if outcome == 'caught':
        assert value['phases']['native_command']['failed'] == 1
    assert timing.validate_timing(value) == value
    assert report(tmp_path, value)['distributions']['iteration_total:wall']['count'] == 1


@pytest.mark.parametrize('outcome', ['returned', 'error'])
def test_root_failure_must_match_status(loop, tmp_path, outcome):
    value = finished(loop, outcome)
    value['phases']['iteration']['failed'] = int(outcome == 'returned')
    with pytest.raises(ValueError):
        timing.validate_timing(value)
    with pytest.raises(ValueError):
        report(tmp_path, value)


def test_outcome_and_native_counts_are_both_checked(loop):
    value = finished(loop, 'caught')
    assert timing.validate_timing(value) == value
    value['phases']['iteration']['failed'] = 1
    with pytest.raises(ValueError):
        timing.validate_timing(value)
    value['phases']['iteration']['failed'] = 0
    value['native_io']['failed_calls'] = 0
    with pytest.raises(ValueError):
        timing.validate_timing(value)


@pytest.mark.parametrize('clock', timing.CLOCKS)
def test_no_sleep_calls_cannot_have_measured_sleep(loop, tmp_path, clock):
    loop.step()
    timing.loop_sleep(loop, 0, loop.advance)
    loop.step()
    value = timing.previous_timing(loop)
    value['gap']['sleep_calls'] = 0
    # Keep all gap arithmetic valid and isolate one clock's contradiction.
    for other in timing.CLOCKS:
        if other != clock:
            sleep = value['gap']['intentional_sleep_ns'][other]
            value['gap']['intentional_sleep_ns'][other] = 0
            value['gap']['other_gap_ns'][other] += sleep
    with pytest.raises(ValueError):
        timing.validate_timing(value)
    with pytest.raises(ValueError):
        report(tmp_path, value)


@pytest.mark.parametrize('complete', [True, False])
def test_no_sleep_calls_cannot_have_requested_delay(loop, tmp_path, complete):
    value = finished(loop)
    if not complete:
        value['gap'].update(complete=False, total_ns=None,
                            intentional_sleep_ns=None, other_gap_ns=None)
    value['gap']['requested_sleep_ns'] = 1
    with pytest.raises(ValueError):
        timing.validate_timing(value)
    with pytest.raises(ValueError):
        report(tmp_path, value)


def test_zero_delay_and_interrupted_sleep_are_readable(loop, tmp_path):
    loop.step()
    timing.loop_sleep(loop, 0, loop.advance)
    def interrupted():
        loop.advance()
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        timing.loop_sleep(loop, 1, interrupted)
    loop.step()
    value = timing.previous_timing(loop)
    assert value['gap']['sleep_calls'] == 2 and value['gap']['sleep_failed'] == 1
    assert value['gap']['intentional_sleep_ns']['wall'] == 20
    timing.validate_timing(value)
    report(tmp_path, value)


def test_zero_delay_call_is_readable(loop, tmp_path):
    loop.step()
    timing.loop_sleep(loop, 0, loop.advance)
    loop.step()
    value = timing.previous_timing(loop)
    assert value['gap']['sleep_calls'] == 1
    assert value['gap']['requested_sleep_ns'] == 0
    assert value['gap']['intentional_sleep_ns']['wall'] == 10
    timing.validate_timing(value)
    report(tmp_path, value)


def test_final_gap_and_incomplete_partition_remain_unknown(loop, tmp_path, monkeypatch):
    loop.step()
    setup = SetupTiming(None)
    setup.capture_final_iteration(loop)
    value = setup.final_iteration
    assert value['gap']['complete'] is False and value['gap']['total_ns'] is None
    timing.validate_timing(value)
    report(tmp_path, value)

    original = timing.Ledger
    def invalid_ledger():
        ledger = original()
        ledger.valid = False
        return ledger
    monkeypatch.setattr(timing, 'Ledger', invalid_ledger)
    loop.step('caught')
    loop.step()
    value = timing.previous_timing(loop)
    assert value['partition_complete'] is False
    assert value['totals_ns'] is None and value['phases'] == {}
    timing.validate_timing(value)
    report(tmp_path, value)
