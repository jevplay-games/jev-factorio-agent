"""Observation partition availability and reconciliation in offline reports."""
import json

import pytest

from jev_factorio.latency_report import analyze
from jev_factorio.observation import ObservationProfile


@pytest.fixture
def profiles():
    clock = [0, 0]
    profile = ObservationProfile(clock=lambda: clock[0], cpu_clock=lambda: clock[1])
    def during_call():
        clock[:] = [8, 3]
        return profile.summary()
    incomplete = profile.rpc('other', during_call)
    clock[:] = [12, 5]
    return profile.summary(), incomplete


def report(tmp_path, *profiles):
    path = tmp_path / 'capture.jsonl'
    path.write_text(json.dumps({'observation_profiles': list(profiles)}) + '\n')
    return analyze(path)


def test_mixed_partitions_and_legacy_preserve_coverage(tmp_path, profiles):
    complete, incomplete = profiles
    legacy = {'schema': 1, 'total_ns': 17}
    result = report(tmp_path, complete, incomplete, legacy)
    assert result['observation_profiles'] == 3
    assert result['reconciled_partitions'] == 1
    assert result['incomplete_partitions'] == 1
    assert result['legacy_profiles_without_cpu_partition'] == 1
    distributions = result['distributions']
    assert distributions['observation_wall']['count'] == 3
    assert distributions['observation_process_cpu']['count'] == 2
    for clock, partition in [('wall', complete['wall_partition_ns']),
                             ('cpu', complete['process_cpu_partition_ns'])]:
        for part, value in partition.items():
            sample = distributions[f'observation_exclusive_{clock}:{part}']
            assert sample['count'] == 1
            assert sample['total_ns'] == value
    only_incomplete = report(tmp_path, incomplete, legacy)
    assert not any(key.startswith('observation_exclusive_') for key in only_incomplete['distributions'])


@pytest.mark.parametrize('flag', [None, 0, 1, 'true'])
def test_invalid_flag_rejected(tmp_path, profiles, flag):
    complete, _ = profiles
    complete['partition_complete'] = flag
    with pytest.raises(ValueError, match='Invalid latency record'):
        report(tmp_path, complete)


def test_missing_flag_rejected(tmp_path, profiles):
    complete, _ = profiles
    del complete['partition_complete']
    with pytest.raises(ValueError, match='Invalid latency record'):
        report(tmp_path, complete)


@pytest.mark.parametrize('field', ['wall_partition_ns', 'process_cpu_partition_ns', 'unattributed_wall_ns'])
def test_incomplete_cannot_claim_measurement(tmp_path, profiles, field):
    complete, incomplete = profiles
    incomplete[field] = complete[field]
    with pytest.raises(ValueError, match='Invalid latency record'):
        report(tmp_path, incomplete)


@pytest.mark.parametrize('residual', [None, -1, True, 100])
def test_complete_residual_must_match_wall_partition(tmp_path, profiles, residual):
    complete, _ = profiles
    complete['unattributed_wall_ns'] = residual
    with pytest.raises(ValueError, match='Invalid latency record'):
        report(tmp_path, complete)


def test_optional_residual_and_unavailable_fields_may_be_absent(tmp_path, profiles):
    complete, incomplete = profiles
    del complete['unattributed_wall_ns']
    for field in ('wall_partition_ns', 'process_cpu_partition_ns', 'unattributed_wall_ns'):
        del incomplete[field]
    result = report(tmp_path, complete, incomplete)
    assert (result['reconciled_partitions'], result['incomplete_partitions']) == (1, 1)


@pytest.mark.parametrize('field', ['wall_partition_ns', 'process_cpu_partition_ns'])
def test_partition_reconciles_against_its_own_clock(tmp_path, profiles, field):
    complete, _ = profiles
    complete[field]['unattributed'] += 1
    with pytest.raises(ValueError, match='Invalid latency record'):
        report(tmp_path, complete)
