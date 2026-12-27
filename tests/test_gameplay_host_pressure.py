import json
from pathlib import Path

import pytest

from jev_factorio.observation import host_pressure


MEMORY = 'MemTotal: 100 kB\nMemAvailable: 30 kB\n'
ROW = 'some avg10=1.25 avg60=0 avg300=100 total=9007199254740993\n'


def tree(tmp_path, memory=MEMORY, pressure=None):
    (tmp_path / 'meminfo').write_text(memory)
    if pressure is not None:
        (tmp_path / 'pressure').mkdir()
        (tmp_path / 'pressure' / 'cpu').write_text(pressure)
    return tmp_path


def unavailable(result):
    assert result['available'] is False
    assert result['reason'] == 'host_counters_unavailable'
    assert 'memory' not in result and 'pressure' not in result
    assert 'secret' not in json.dumps(result)


def test_partial_support_zeros_and_exact_total(tmp_path):
    root = tree(tmp_path, 'MemTotal: 0 kB\nMemAvailable: 0 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\nsecret: ignored\n', '\n' + ROW + '  \n')
    result = host_pressure(root)
    assert result['available'] is True
    assert result['memory'] == {'MemTotal_kib': 0, 'MemAvailable_kib': 0, 'SwapTotal_kib': 0, 'SwapFree_kib': 0}
    assert result['pressure'] == {'cpu': {'some': {'avg10': 1.25, 'avg60': 0, 'avg300': 100, 'total': 9007199254740993}}}
    assert type(result['pressure']['cpu']['some']['total']) is int


def test_no_pressure_or_swap_is_supported(tmp_path):
    result = host_pressure(tree(tmp_path))
    assert result['available'] is True
    assert result['pressure'] == {}
    assert result['memory'] == {'MemTotal_kib': 100, 'MemAvailable_kib': 30}


@pytest.mark.parametrize('pressure', [
    ROW + ROW.replace('some', 'ful'),
    '', '\n  \n', 'som avg10=0 avg60=0 avg300=0 total=0\n',
])
@pytest.mark.parametrize('kind', ['cpu', 'memory', 'io'])
def test_present_pressure_with_invalid_rows_is_unavailable(tmp_path, pressure, kind):
    tree(tmp_path, pressure=pressure)
    if kind != 'cpu':
        (tmp_path / 'pressure' / 'cpu').rename(tmp_path / 'pressure' / kind)
    unavailable(host_pressure(tmp_path))


@pytest.mark.parametrize('memory', [
    '', 'secret: 1 kB\n', 'MemTotal: 100 kB\n',
    MEMORY + 'MemTotal: 100 kB\n',
    'MemTotal: 100 MB\nMemAvailable: 30 kB\n',
    'MemTotal: -1 kB\nMemAvailable: 0 kB\n',
    'MemTotal: 100 kB extra\nMemAvailable: 30 kB\n',
    'MemTotal: 100 kB\nMemAvailable: 101 kB\n',
    MEMORY + 'SwapTotal: 10 kB\nSwapFree 5 kB\n',
    MEMORY + 'SwapTotal=10 kB\n',
    MEMORY + 'MemAvailable 30 kB\n',
    MEMORY + 'SwapTotal: 1 kB\nSwapFree: 2 kB\n',
])
def test_bad_memory_is_unavailable(tmp_path, memory):
    unavailable(host_pressure(tree(tmp_path, memory, ROW)))


@pytest.mark.parametrize('pressure', [
    ROW.replace('1.25', '1_0'),
    ROW.replace('avg60=0', 'avg60=-1e-999'),
    ROW.replace('avg300=100', 'avg300=１００'),
    ROW.replace('100', '100.000000000000001'),
    ROW + ROW, 'some avg10=0 avg10=0 avg60=0 avg300=0 total=0\n',
    'some avg10=0 avg60=0 avg300=0\n',
    'some avg10=nan avg60=0 avg300=0 total=0\n',
    'some avg10=101 avg60=0 avg300=0 total=0\n',
    'some avg10=-1 avg60=0 avg300=0 total=0\n',
    'some avg10=0 avg60=0 avg300=0 total=-1\n',
    'some avg10=0 avg60=0 avg300=0 total=1.5\n',
    'some avg10=0 avg60=0 avg300=0 total=0 secret\n',
])
def test_bad_pressure_is_unavailable(tmp_path, pressure):
    unavailable(host_pressure(tree(tmp_path, pressure=pressure)))


@pytest.mark.parametrize('target', ['meminfo', 'pressure/cpu'])
def test_invalid_bytes_are_unavailable(tmp_path, target):
    tree(tmp_path, pressure=ROW)
    (tmp_path / target).write_bytes(b'\xffsecret')
    unavailable(host_pressure(tmp_path))


@pytest.mark.parametrize('target', ['meminfo', 'pressure/cpu'])
def test_unreadable_counters_are_unavailable(tmp_path, target, monkeypatch):
    tree(tmp_path, pressure=ROW)
    original = Path.read_text
    def read_text(path, *args, **kwargs):
        if path == tmp_path / target:
            raise PermissionError('secret')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'read_text', read_text)
    unavailable(host_pressure(tmp_path))
