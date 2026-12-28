"""Gameplay host telemetry rejects malformed proc fixtures without disrupting records."""
import json
import os

import pytest

from jev_factorio.observation import host_pressure


VALID_MEM = 'MemTotal: 100 kB\nMemAvailable: 30 kB\nSwapTotal: 20 kB\nSwapFree: 10 kB\n'
VALID_PSI = 'some avg10=100 avg60=0 avg300=1.25 total=123\n'


@pytest.fixture
def proc(tmp_path):
    (tmp_path / 'meminfo').write_text(VALID_MEM + 'SecretHostDetail: 123 kB\n')
    (tmp_path / 'pressure').mkdir()
    for resource in ('cpu', 'memory', 'io'):
        (tmp_path / 'pressure' / resource).write_text(VALID_PSI)
    return tmp_path


@pytest.mark.parametrize('bad', [
    'MemTotal: 100 MB\n', 'MemTotal: -1 kB\n', 'MemTotal: 1\n',
    'MemTotal: 1 kB\nMemTotal: 1 kB\n',
    VALID_MEM + 'MemAvailable:1 kB\n',
    'SwapFree:1 kB\nMemTotal: 100 kB\n',
])
def test_invalid_memory_is_unavailable_and_other_evidence_survives(proc, bad):
    (proc / 'meminfo').write_text(bad)
    sample = host_pressure(proc)
    assert sample['memory'] is None
    assert sample['pressure']['cpu']['some']['avg10'] == 100
    assert sample['available']


@pytest.mark.parametrize('key', ['MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree'])
@pytest.mark.parametrize('separator', ['', '::'])
def test_invalid_memory_separator_rejects_memory_without_losing_psi(proc, key, separator):
    (proc / 'meminfo').write_text(f'{key}{separator} 100 kB\n')
    sample = host_pressure(proc)
    assert sample['memory'] is None
    assert sample['pressure']['cpu']['some']['avg10'] == 100
    assert sample['available']

    for resource in ('cpu', 'memory', 'io'):
        (proc / 'pressure' / resource).unlink()
    sample = host_pressure(proc)
    assert sample['memory'] is None
    assert sample['available'] is False


@pytest.mark.parametrize('bad', [
    'some avg10=101 avg60=0 avg300=0 total=1\n',
    'some avg10=nan avg60=0 avg300=0 total=1\n',
    'some avg10=-1 avg60=0 avg300=0 total=1\n',
    'some avg10=1 avg60=0 avg300=0 total=-1\n',
    'some avg10=1 avg60=0 avg300=0\n',
    'some avg10=1 avg60=0 avg300=0 total=1 avg10=2\n',
    VALID_PSI + VALID_PSI,
    'some avg10=1 avg60=0 avg300=0 total=1 extra=3\n',
    '',
])
def test_invalid_pressure_is_unavailable_without_losing_other_resources(proc, bad):
    (proc / 'pressure' / 'memory').write_text(bad)
    sample = host_pressure(proc)
    assert sample['pressure']['memory'] is None
    assert sample['pressure']['cpu']['some']['total'] == 123
    assert sample['memory']['MemTotal_kib'] == 100
    json.dumps(sample, allow_nan=False)


def test_partial_cpu_and_missing_evidence_are_explicit_and_private(proc):
    (proc / 'meminfo').write_text('MemTotal: 100 kB\nSecretHostDetail: 123 kB\n')
    (proc / 'pressure' / 'io').unlink()
    sample = host_pressure(proc)
    assert sample['memory'] == {'MemTotal_kib': 100}
    assert set(sample['memory_missing']) == {'MemAvailable', 'SwapTotal', 'SwapFree'}
    assert set(sample['pressure']['cpu']) == {'some'}
    assert sample['pressure']['io'] is None
    assert 'SecretHostDetail' not in json.dumps(sample, allow_nan=False)


def test_missing_all_evidence_does_not_interrupt_observation(tmp_path):
    sample = host_pressure(tmp_path)
    assert sample['available'] is False
    assert sample['reason'] == 'host_counters_unavailable'
    assert sample['memory'] is None
    assert all(value is None for value in sample['pressure'].values())
    json.dumps(sample, allow_nan=False)


def test_missing_nonblocking_flag_makes_all_evidence_unavailable(proc, monkeypatch):
    def unexpected_open(*args, **kwargs):
        pytest.fail('unsupported nonblocking reads must not open files')

    with monkeypatch.context() as patch:
        patch.delattr(os, 'O_NONBLOCK', raising=False)
        patch.setattr(os, 'open', unexpected_open)
        sample = host_pressure(proc)
    assert sample['available'] is False
    assert sample['reason'] == 'host_counters_unavailable'
    assert sample['memory'] is None
    assert all(value is None for value in sample['pressure'].values())
