"""The fixture must validate instrumentation before reporting timings."""
import pytest

from benchmarks import benchmark_observation_attribution as bench


@pytest.mark.parametrize('clock', ['wall', 'cpu'])
@pytest.mark.parametrize('row_name', ['helper', 'rpc'])
def test_sum_preserving_nested_timing_corruption_is_rejected(clock, row_name):
    rpc = {'count': 1, 'failed': 0, 'total_ns': 3, 'max_ns': 3,
           'exclusive_ns': 3, 'process_cpu_ns': 3,
           'exclusive_process_cpu_ns': 3, 'request_bytes': 10, 'response_bytes': 10}
    helper = {'count': 1, 'failed': 0, 'total_ns': 10, 'max_ns': 10,
              'exclusive_ns': 5, 'process_cpu_ns': 10,
              'exclusive_process_cpu_ns': 5}
    summary = {'partition_complete': True, 'calls': {'campaign_snapshot': rpc},
               'subcalls': {'entities': helper}, 'total_ns': 12, 'process_cpu_ns': 12,
               'decode_ns': 2,
               'wall_partition_ns': {'rpc': 3, 'helpers': 5, 'decode': 2, 'unattributed': 2},
               'process_cpu_partition_ns': {'rpc': 3, 'helpers': 5, 'decode': 2, 'unattributed': 2}}
    bench._validate_profile(summary, 10)
    row = helper if row_name == 'helper' else rpc
    partition = summary['wall_partition_ns' if clock == 'wall' else 'process_cpu_partition_ns']
    exclusive = 'exclusive_ns' if clock == 'wall' else 'exclusive_process_cpu_ns'
    partition_key = 'helpers' if row_name == 'helper' else 'rpc'
    row[exclusive] -= 1
    partition[partition_key] -= 1
    partition['unattributed'] += 1
    with pytest.raises(ValueError, match='profil'):
        bench._validate_profile(summary, 10)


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
