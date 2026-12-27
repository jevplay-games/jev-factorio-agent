"""The fixture must validate instrumentation before reporting timings."""
import pytest

from benchmarks import benchmark_observation_attribution as bench


@pytest.mark.parametrize('damage', ['missing_rpc', 'request_bytes', 'response_bytes',
                                    'wall_partition', 'cpu_partition', 'incomplete'])
def test_bad_profile_never_publishes_aggregates(monkeypatch, damage):
    original = bench.ObservationProfile
    summaries = 0
    published = []

    class DamagedProfile(original):
        def rpc(self, name, operation, request_bytes=0):
            if damage == 'missing_rpc':
                return operation()
            return super().rpc(name, operation, request_bytes)

        def summary(self):
            nonlocal summaries
            result = super().summary()
            summaries += 1
            if summaries == 10:
                if damage in ('request_bytes', 'response_bytes'):
                    result['calls']['campaign_snapshot'][damage] += 1
                elif damage == 'wall_partition':
                    result['wall_partition_ns']['rpc'] += 1
                elif damage == 'cpu_partition':
                    result['process_cpu_partition_ns']['decode'] += 1
                elif damage == 'incomplete':
                    result['partition_complete'] = False
            return result

    monkeypatch.setattr(bench, 'ObservationProfile', DamagedProfile)
    monkeypatch.setattr(bench, 'distribution', lambda values: published.append(values))
    with pytest.raises(ValueError, match='profil'):
        bench.benchmark(20)
    assert published == []


def test_valid_minimum_run_accepts_zero_durations(monkeypatch):
    original = bench.ObservationProfile

    class ZeroClockProfile(original):
        def __init__(self):
            super().__init__(clock=lambda: 0, cpu_clock=lambda: 0)

    monkeypatch.setattr(bench, 'ObservationProfile', ZeroClockProfile)
    result = bench.benchmark(20)
    assert result['samples_per_arm'] == 20
    assert result['evidence_kind'] == 'deterministic_fixture_not_native_game'
    assert result['outputs_equal'] is True
    for arm in result['arms'].values():
        assert arm['wall']['count'] == arm['process_cpu']['count'] == 20
