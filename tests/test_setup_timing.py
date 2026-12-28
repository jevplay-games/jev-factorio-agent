import json
import os
from pathlib import Path
import subprocess
import sys
import pytest

from jev_factorio.setup_timing import (BACKEND_STAGES, LEGACY_SETUP_STAGES,
                                       STAGES, SetupTiming)


def test_setup_boundaries_follow_preflight_before_run_writer_readiness():
    assert STAGES == (
        'setup_start', 'preflight_ready', 'research_ready', 'dashboard_ready',
        'backend_ready', 'controller_ready', 'outputs_ready', 'initialized',
    )
    assert LEGACY_SETUP_STAGES == (
        'setup_start', 'research_ready', 'dashboard_ready', 'preflight_ready',
        'backend_ready', 'controller_ready', 'outputs_ready', 'initialized',
    )

    timing = SetupTiming(None)
    for stage in LEGACY_SETUP_STAGES:
        timing.mark(stage)
    assert timing.result()['status'] == 'partial'


def test_setup_boundaries_are_ordered_nonoverlapping_and_content_free(tmp_path):
    walls = iter(range(100, 100 + 10 * len(STAGES), 10))
    cpus = iter(range(20, 20 + 3 * len(STAGES), 3))
    timing = SetupTiming(tmp_path / 'result.json', wall_clock=lambda: next(walls),
                         cpu_clock=lambda: next(cpus))
    for stage in STAGES:
        timing.mark(stage)
    timing.write()
    result = json.loads((tmp_path / 'result.json').read_text())
    assert result['schema'] == 'jev.setup-timing.v1'
    assert result['status'] == 'complete'
    assert [(row['from'], row['to']) for row in result['phases']] == list(zip(STAGES, STAGES[1:]))
    assert all(row['wall_ns'] == 10 and row['process_cpu_ns'] == 3 for row in result['phases'])
    assert not ({'path', 'session_id', 'actor', 'command', 'payload'} & set(result))
    timing.write()
    assert json.loads((tmp_path / 'result.json').read_text()) == result


def test_failed_or_regressing_setup_is_partial(tmp_path):
    timing = SetupTiming(tmp_path / 'partial.json', wall_clock=iter((10, 9)).__next__,
                         cpu_clock=iter((1, 2)).__next__)
    timing.mark('setup_start')
    timing.mark('research_ready')
    timing.write()
    result = json.loads((tmp_path / 'partial.json').read_text())
    assert result['status'] == 'partial'
    assert result['phases'] == []


def test_fle_backend_subphases_are_nested_without_counting_them_twice(tmp_path):
    walls = iter(range(100, 1000, 10))
    cpus = iter(range(20, 200, 2))
    timing = SetupTiming(tmp_path / 'backend.json', backend_expected=True,
                         wall_clock=lambda: next(walls),
                         cpu_clock=lambda: next(cpus))
    for stage in STAGES:
        timing.mark(stage)
        if stage == 'dashboard_ready':
            for detail in BACKEND_STAGES:
                timing.mark_backend(detail)
    data = timing.result()
    assert data['status'] == 'complete'
    assert [row['to'] for row in data['backend_phases']] == list(BACKEND_STAGES[1:])
    outer = next(row for row in data['phases'] if row['from'] == 'dashboard_ready')
    assert sum(row['wall_ns'] for row in data['backend_phases']) <= outer['wall_ns']


def test_bad_final_timing_cannot_mask_existing_step_error(tmp_path):
    class BrokenLoop:
        @property
        def _timing_pending(self):
            raise TypeError('diagnostic failed')

    timing = SetupTiming(tmp_path / 'partial.json')
    with pytest.raises(RuntimeError, match='original step failure'):
        try:
            raise RuntimeError('original step failure')
        finally:
            timing.capture_final_iteration_safely(BrokenLoop())
    assert timing.result()['status'] == 'partial'


def test_one_step_mock_cli_publishes_setup_without_secret_or_identifiers(tmp_path):
    result = tmp_path / 'setup.json'
    env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src'),
           'TYPESAFE_API_KEY': 'secret-never-in-setup-result'}
    proc = subprocess.run([
        sys.executable, '-m', 'jev_factorio', '--backend', 'mock',
        '--controller', 'hierarchical', '--mock-model', '--target', 'bootstrap_mining',
        '--factory-scheduling', 'ready-work', '--steps', '1', '--tick-seconds', '0',
        '--setup-timing-file', str(result),
    ], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(result.read_text())
    assert data['status'] == 'complete'
    assert len(data['phases']) == len(STAGES) - 1
    assert data['final_iteration']['partition_complete'] is True
    assert data['final_iteration']['gap']['complete'] is False
    assert data['final_iteration']['phases']['iteration']['calls'] == 1
    assert 'secret-never-in-setup-result' not in result.read_text()
    assert str(tmp_path) not in result.read_text()


def test_failed_research_setup_publishes_partial_without_starting_step(tmp_path):
    occupied = tmp_path / 'occupied'
    occupied.mkdir()
    result = tmp_path / 'partial.json'
    proc = subprocess.run([
        sys.executable, '-m', 'jev_factorio', '--backend', 'mock',
        '--controller', 'hierarchical', '--mock-model', '--target', 'bootstrap_mining',
        '--steps', '1', '--tick-seconds', '0', '--run-dir', str(occupied),
        '--setup-timing-file', str(result),
    ], cwd=tmp_path,
        env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')},
        capture_output=True, text=True, timeout=30)
    assert proc.returncode != 0
    data = json.loads(result.read_text())
    assert data['status'] == 'partial'
    assert data['final_iteration'] is None
    assert [(row['from'], row['to']) for row in data['phases']] == [
        ('setup_start', 'preflight_ready')]
    assert all(row['wall_ns'] >= 0 and row['process_cpu_ns'] >= 0
               for row in data['phases'])


def _injected_timing(samples, *, backend_expected=True):
    samples = iter(samples)
    current = [None]

    def wall():
        current[0] = next(samples)
        return current[0][0]

    return SetupTiming(None, backend_expected=backend_expected, wall_clock=wall,
                       cpu_clock=lambda: current[0][1], thread_clock=lambda: current[0][2])


def _assert_prefixes(timing, outer, backend):
    for result in (timing.result(), timing.profile_result()):
        assert result['status'] == 'partial'
        assert [(r['from'], r['to']) for r in result['phases']] == list(zip(outer, outer[1:]))
        assert [(r['from'], r['to']) for r in result['backend_phases']] == list(zip(backend, backend[1:]))


@pytest.mark.parametrize('clock', [0, 1])
@pytest.mark.parametrize('boundary', ['attach_start', 'backend_ready'])
def test_cross_boundary_clock_regression_keeps_only_valid_prefixes(clock, boundary):
    samples = [[10 * i, 10 * i, 10 * i] for i in range(1, 13)]
    # The backend's first sample follows dashboard; backend_ready follows fair_ready.
    index = 4 if boundary == 'attach_start' else 8
    samples[index][clock] = samples[index - 1][clock] - 1
    timing = _injected_timing(samples)
    for stage in STAGES[:4]:
        timing.mark(stage)
    for stage in BACKEND_STAGES:
        timing.mark_backend(stage)
    for stage in STAGES[4:]:
        timing.mark(stage)
    _assert_prefixes(timing, STAGES[:4], () if index == 4 else BACKEND_STAGES)


@pytest.mark.parametrize('location', ['before_dashboard', 'after_backend', 'unexpected_backend'])
def test_out_of_place_backend_marks_are_refused(location):
    timing = _injected_timing([(i, i, i) for i in range(1, 20)],
                              backend_expected=location != 'unexpected_backend')
    if location == 'before_dashboard':
        timing.mark('setup_start')
        timing.mark_backend('attach_start')
        _assert_prefixes(timing, STAGES[:1], ())
    else:
        for stage in STAGES[:4]:
            timing.mark(stage)
        if location == 'after_backend':
            for stage in BACKEND_STAGES:
                timing.mark_backend(stage)
            timing.mark('backend_ready')
        timing.mark_backend('attach_start')
        _assert_prefixes(timing, STAGES[:5] if location == 'after_backend' else STAGES[:4],
                         BACKEND_STAGES if location == 'after_backend' else ())


def test_missing_boundary_never_creates_a_spanning_phase():
    timing = _injected_timing([(i, i, i) for i in range(1, 10)], backend_expected=False)
    for stage in ('setup_start', 'preflight_ready', 'dashboard_ready', 'backend_ready'):
        timing.mark(stage)
    _assert_prefixes(timing, STAGES[:2], ())


@pytest.mark.parametrize('backend_expected', [False, True])
def test_equal_timestamps_and_valid_nested_setup(backend_expected):
    timing = _injected_timing([(10, 10, 10)] * 20, backend_expected=backend_expected)
    for stage in STAGES:
        timing.mark(stage)
        if stage == 'dashboard_ready' and backend_expected:
            for detail in BACKEND_STAGES:
                timing.mark_backend(detail)
    for result in (timing.result(), timing.profile_result()):
        assert result['status'] == 'complete'
        assert len(result['phases']) == len(STAGES) - 1
        assert len(result['backend_phases']) == (len(BACKEND_STAGES) - 1 if backend_expected else 0)
        assert all(row['wall_ns'] == row['process_cpu_ns'] == 0
                   for row in result['phases'] + result['backend_phases'])


def test_thread_switch_suppresses_thread_cpu_even_if_counter_increases(monkeypatch):
    import jev_factorio.setup_timing as module

    first, second = object(), object()
    identities = iter([first, first, second, second, second, second, second, second])
    monkeypatch.setattr(module.threading, 'current_thread', lambda: next(identities))
    timing = _injected_timing([(i, i, i) for i in range(1, 9)], backend_expected=False)
    for stage in STAGES:
        timing.mark(stage)
    assert timing.result()['status'] == 'complete'
    profile = timing.profile_result()
    assert profile['status'] == 'complete'
    assert profile['clocks']['thread_cpu'] is None
    assert all(row['thread_cpu_ns'] is None for row in profile['phases'])


def test_refused_mark_does_not_sample_clocks_or_add_later_evidence():
    calls = []
    def clock():
        calls.append(1)
        return len(calls)

    timing = SetupTiming(None, backend_expected=True, wall_clock=clock, cpu_clock=clock)
    timing.mark('setup_start')
    timing.mark_backend('attach_start')
    timing.mark('preflight_ready')
    assert len(calls) == 2
    _assert_prefixes(timing, STAGES[:1], ())
