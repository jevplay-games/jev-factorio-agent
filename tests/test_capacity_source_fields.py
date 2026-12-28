"""Proc fixture validation through the public read-only sampling interface."""
import pytest

from jev_factorio.capacity_audit import compare_samples, read_sample
from test_capacity_audit import fixture_tree


def sample(proc, cg):
    return read_sample(proc_root=proc, cgroup_root=cg)


def assert_independent(report):
    assert report['capacity']['visible_cpu_quota_ceiling'] == 2
    assert report['capacity']['restricting_quota_levels'] == [1]
    assert report['pressure']['io']['some']['total_usec'] == 100
    assert report['vmstat_delta']['pswpin']['state'] == 'measured'
    assert report['infrastructure_changed'] is False


@pytest.mark.parametrize('field', ['MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree'])
@pytest.mark.parametrize('suffix', [' 1 kB', ':: 1 kB', ':1 kB', '::1 kB'])
def test_each_known_memory_field_requires_one_colon(tmp_path, field, suffix):
    proc, cg, _ = fixture_tree(tmp_path)
    valid_field = 'SwapFree' if field == 'MemAvailable' else 'MemAvailable'
    (proc / 'meminfo').write_text(f'{field}{suffix}\n{valid_field}: 2 kB\n')
    assert compare_samples(sample(proc, cg), sample(proc, cg))['memory'] == {}


@pytest.mark.parametrize('bad', [
    'MemAvailable 1 kB\n', 'MemAvailable:: 1 kB\n',
    'MemTotal: 0 kB\nMemAvailable: 1 kB\n',
    'SwapTotal: 1 kB\nSwapFree: 2 kB\n',
])
def test_bad_memory_is_unknown_and_recovers(tmp_path, bad):
    proc, cg, _ = fixture_tree(tmp_path)
    path = proc / 'meminfo'
    valid = path.read_text()
    before = sample(proc, cg)
    path.write_text(bad)
    files = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    invalid = sample(proc, cg)
    assert files == {p: p.read_bytes() for p in files}
    report = compare_samples(before, invalid)
    assert report['memory'] == {}
    assert_independent(report)
    path.write_text(valid)
    recovered = compare_samples(invalid, sample(proc, cg))
    assert recovered['memory']['MemAvailable_bytes'] == 1024 * 1024
    assert recovered['memory']['SwapFree_bytes'] == 1024 * 1024


@pytest.mark.parametrize('resource', ['cpu', 'memory'])
@pytest.mark.parametrize('value', ['1_0', '+1', '1e1', '.5', '1.', 'NaN', 'inf', '-0'])
def test_bad_pressure_is_unknown_in_both_delta_directions_and_recovers(tmp_path, resource, value):
    proc, cg, _ = fixture_tree(tmp_path)
    path = proc / 'pressure' / resource
    before = sample(proc, cg)
    path.write_text(f'some avg10={value} avg60=1 avg300=0 total=110\n')
    invalid = sample(proc, cg)
    report = compare_samples(before, invalid)
    assert report['pressure'][resource] is None
    for kind in ('some', 'full'):
        assert report['pressure_total_delta_usec'][resource][kind] == {'state': 'unknown', 'value': None}
    assert_independent(report)
    path.write_text('some avg10=0 avg60=1.25 avg300=100 total=120\n')
    recovered = sample(proc, cg)
    assert compare_samples(invalid, recovered)['pressure_total_delta_usec'][resource]['some']['state'] == 'unknown'
    path.write_text('some avg10=0 avg60=1.25 avg300=100 total=125\n')
    report = compare_samples(recovered, sample(proc, cg))
    assert report['pressure_total_delta_usec'][resource]['some'] == {'state': 'measured', 'value': 5}


@pytest.mark.parametrize('field', ['avg10', 'avg60', 'avg300'])
def test_each_pressure_average_requires_proc_syntax(tmp_path, field):
    proc, cg, _ = fixture_tree(tmp_path)
    values = {'avg10': '0', 'avg60': '0', 'avg300': '0'}
    values[field] = '1_0'
    (proc / 'pressure' / 'io').write_text(
        'some ' + ' '.join(f'{key}={value}' for key, value in values.items()) + ' total=1\n')
    report = compare_samples(sample(proc, cg), sample(proc, cg))
    assert report['pressure']['io'] is None
    assert report['pressure_total_delta_usec']['io']['some']['state'] == 'unknown'


@pytest.mark.parametrize('memory,expected', [
    ('MemAvailable: 0 kB\nUnknown:: stuff\n', {'MemAvailable_bytes': 0}),
    ('SwapFree: 5 kB\n', {'SwapFree_bytes': 5120}),
    ('MemTotal: 0 kB\nMemAvailable: 0 kB\nSwapTotal: 5 kB\nSwapFree: 5 kB\n',
     {'MemTotal_bytes': 0, 'MemAvailable_bytes': 0, 'SwapTotal_bytes': 5120, 'SwapFree_bytes': 5120}),
    ('', {}),
])
def test_missing_and_zero_memory_are_valid(tmp_path, memory, expected):
    proc, cg, _ = fixture_tree(tmp_path)
    (proc / 'meminfo').write_text(memory)
    assert compare_samples(sample(proc, cg), sample(proc, cg))['memory'] == expected


def test_valid_pressure_rows_and_unrelated_fields(tmp_path):
    proc, cg, _ = fixture_tree(tmp_path)
    (proc / 'pressure' / 'cpu').write_text(
        'other anything\nsome avg10=0 avg60=1.25 avg300=100 total=0\n'
        'full avg10=100.00 avg60=0 avg300=0.01 total=0\n')
    report = compare_samples(sample(proc, cg), sample(proc, cg))
    assert report['pressure']['cpu']['some']['avg60'] == 1.25
    assert report['pressure']['cpu']['full']['total_usec'] == 0
    assert report['pressure_total_delta_usec']['cpu']['some'] == {'state': 'measured', 'value': 0}
