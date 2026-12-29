import json
import threading

import pytest

from jev_factorio.setup_timing import BACKEND_STAGES, STAGES, SetupTiming


def make_timing(thread_clock):
    return SetupTiming(None, backend_expected=True,
                       wall_clock=iter(range(100, 1000, 10)).__next__,
                       cpu_clock=iter(range(20, 200, 2)).__next__,
                       thread_clock=thread_clock)


def run_setup(timing, switch=None):
    request, done = threading.Event(), threading.Event()
    errors = []
    operation = []

    def worker():
        if request.wait(5) and operation:
            try:
                method, stage = operation
                getattr(timing, method)(stage)
            except BaseException as exc:
                errors.append(exc)
            finally:
                done.set()

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        for stage in STAGES:
            calls = [('mark', stage)]
            if stage == 'dashboard_ready':
                calls += [('mark_backend', name) for name in BACKEND_STAGES]
            for method, name in calls:
                if (method, name) == switch:
                    operation.extend((method, name))
                    request.set()
                    assert done.wait(5)
                    assert not errors
                else:
                    getattr(timing, method)(name)
    finally:
        request.set()
        thread.join(5)
    assert not thread.is_alive()


def assert_wall_and_process(profile):
    assert profile['status'] == 'complete'
    assert [(r['wall_ns'], r['process_cpu_ns']) for r in profile['phases']] == [
        (50, 10) if r['from'] == 'dashboard_ready' else (10, 2)
        for r in profile['phases']]
    assert [(r['wall_ns'], r['process_cpu_ns']) for r in profile['backend_phases']] == [(10, 2)] * 3


@pytest.mark.parametrize('switch', [('mark', 'research_ready'),
                                    ('mark_backend', 'instance_ready')])
def test_thread_switch_invalidates_all_thread_phases_even_after_return(switch):
    timing = make_timing(iter(range(10, 100)).__next__)
    run_setup(timing, switch)
    profile = timing.profile_result()
    assert_wall_and_process(profile)
    assert profile['clocks']['thread_cpu'] is None
    assert all(row['thread_cpu_ns'] is None
               for row in profile['phases'] + profile['backend_phases'])
    assert 'thread_id' not in json.dumps(profile)
    assert 'thread_id' not in json.dumps(timing.result())


def test_single_thread_preserves_thread_phases():
    timing = make_timing(iter(range(10, 100)).__next__)
    run_setup(timing)
    profile = timing.profile_result()
    assert_wall_and_process(profile)
    assert profile['clocks']['thread_cpu'] == 'thread_time_ns'
    assert [r['thread_cpu_ns'] for r in profile['phases']] == [
        5 if r['from'] == 'dashboard_ready' else 1 for r in profile['phases']]
    assert [r['thread_cpu_ns'] for r in profile['backend_phases']] == [1] * 3


def test_absent_thread_clock_retains_other_phases(monkeypatch):
    monkeypatch.delattr('jev_factorio.setup_timing.time.thread_time_ns', raising=False)
    timing = make_timing(None)
    run_setup(timing)
    profile = timing.profile_result()
    assert_wall_and_process(profile)
    assert profile['clocks']['thread_cpu'] is None
    assert all(row['thread_cpu_ns'] is None
               for row in profile['phases'] + profile['backend_phases'])


def test_thread_switch_does_not_disable_nested_clock_ordering():
    timing = make_timing(iter(range(10, 100)).__next__)
    # backend_ready follows fair_ready (70), even after switching threads.
    timing.cpu_clock = iter([0, 10, 20, 30, 40, 50, 60, 70, 69, 90, 100, 110]).__next__
    run_setup(timing, ('mark_backend', 'instance_ready'))

    profile = timing.profile_result()
    assert profile['clocks']['thread_cpu'] is None
    assert all(row['thread_cpu_ns'] is None
               for row in profile['phases'] + profile['backend_phases'])
    for result in (timing.result(), profile):
        assert result['status'] == 'partial'
        assert [row['to'] for row in result['phases']] == list(STAGES[1:4])
        assert [row['to'] for row in result['backend_phases']] == list(BACKEND_STAGES[1:])
