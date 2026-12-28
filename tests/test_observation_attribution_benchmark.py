"""The offline benchmark validates every decoded response outside timing."""
import subprocess
import sys

import pytest

from benchmarks import benchmark_observation_attribution as bench


def test_report_counts_and_alternating_order(monkeypatch):
    order = []
    original_loads = bench.json.loads
    original_decode = bench.ObservationProfile.decode
    in_profile = False

    def decode(self, raw):
        nonlocal in_profile
        order.append(True)
        in_profile = True
        try:
            return original_decode(self, raw)
        finally:
            in_profile = False

    def loads(raw, *args, **kwargs):
        if not in_profile:
            order.append(False)
        return original_loads(raw, *args, **kwargs)

    monkeypatch.setattr(bench.ObservationProfile, 'decode', decode)
    monkeypatch.setattr(bench.json, 'loads', loads)
    report = bench.benchmark(20)
    assert order == [arm for i in range(20) for arm in
                     ((True, False) if i % 2 == 0 else (False, True))]
    assert report['outputs_equal'] is True
    assert report['samples_per_arm'] == 20
    for arm in ('false', 'true'):
        for clock in ('wall', 'process_cpu'):
            assert report['arms'][arm][clock]['count'] == 20


@pytest.mark.parametrize('damage', ['reorder', 'boolean', 'float', 'missing', 'additional', 'changed'])
def test_intermittent_profiled_damage_is_rejected(monkeypatch, damage):
    original = bench.ObservationProfile.decode
    calls = 0

    def decode(self, raw):
        nonlocal calls
        result = original(self, raw)
        calls += 1
        if calls == 3:
            if damage == 'reorder':
                result['values'][0:2] = reversed(result['values'][0:2])
            elif damage == 'boolean':
                result['values'][1] = True
            elif damage == 'float':
                result['values'][1] = 1.0
            elif damage == 'missing':
                del result['values']
            elif damage == 'additional':
                result['extra'] = None
            else:
                result['values'][2] = 999
        return result

    monkeypatch.setattr(bench.ObservationProfile, 'decode', decode)
    with pytest.raises(ValueError, match='output'):
        bench.benchmark(20)



def test_comparison_runs_after_both_clock_samples(monkeypatch):
    events = []
    original_wall = bench.time.perf_counter_ns
    original_cpu = bench.time.process_time_ns
    original_compare = bench._same_json

    def wall():
        events.append('wall')
        return original_wall()

    def cpu():
        events.append('cpu')
        return original_cpu()

    def compare(value, expected):
        if type(expected) is dict and 'inventory' in expected:
            assert events[-2:] == ['cpu', 'wall']
            events.append('compare')
        return original_compare(value, expected)

    monkeypatch.setattr(bench.time, 'perf_counter_ns', wall)
    monkeypatch.setattr(bench.time, 'process_time_ns', cpu)
    monkeypatch.setattr(bench, '_same_json', compare)
    bench.benchmark(20)
    assert events.count('compare') == 40

def test_disagreement_fails_with_assertions_disabled():
    script = '''
from benchmarks import benchmark_observation_attribution as b
original = b.ObservationProfile.decode
def damaged(self, raw):
    value = original(self, raw)
    value['values'][1] = True
    return value
b.ObservationProfile.decode = damaged
b.benchmark(20)
'''
    result = subprocess.run([sys.executable, '-O', '-c', script],
                            capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert 'ValueError' in result.stderr
