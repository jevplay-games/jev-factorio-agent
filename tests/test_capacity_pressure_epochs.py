"""Offline pressure and paging continuity checks using disposable proc trees."""

import json

import pytest

from jev_factorio.capacity_audit import compare_samples, read_sample
from test_capacity_audit import fixture_tree


PRESSURE_BEFORE = {
    'cpu': {'some': 100, 'full': 200},
    'memory': {'some': 300, 'full': 400},
    'io': {'some': 500, 'full': 600},
}
PRESSURE_AFTER = {
    'cpu': {'some': 111, 'full': 222},
    'memory': {'some': 333, 'full': 444},
    'io': {'some': 555, 'full': 666},
}
VM_BEFORE = {'pswpin': 10, 'pswpout': 20, 'pgmajfault': 30}
VM_AFTER = {'pswpin': 17, 'pswpout': 29, 'pgmajfault': 43}


def write_counters(proc, pressure, vmstat, boot):
    stat = 'cpu 100 20 30 40 5 6 7 8 9 10\ncpu0 0\n'
    (proc / 'stat').write_text(stat + (f'btime {boot}\n' if boot is not None else ''))
    (proc / 'vmstat').write_text(''.join(f'{key} {value}\n' for key, value in vmstat.items()))
    for resource, rows in pressure.items():
        (proc / 'pressure' / resource).write_text(''.join(
            f'{kind} avg10=2.50 avg60=1.00 avg300=0.50 total={value}\n'
            for kind, value in rows.items()
        ))


def assert_private_paths_omitted(report, tmp_path):
    payload = json.dumps(report, allow_nan=False)
    for private in (str(tmp_path), '/vm/agent', 'PRIVATE', 'boot_epoch', 'identity'):
        assert private not in payload


@pytest.mark.parametrize('boot_before,boot_after,state', [
    (123, 124, 'epoch_changed'),
    (123, None, 'unknown'),
    (None, 123, 'unknown'),
])
def test_pressure_and_paging_require_same_known_boot(tmp_path, boot_before, boot_after, state):
    proc, cg, _ = fixture_tree(tmp_path)
    write_counters(proc, PRESSURE_BEFORE, VM_BEFORE, boot_before)
    before = read_sample(proc_root=proc, cgroup_root=cg)
    write_counters(proc, PRESSURE_AFTER, VM_AFTER, boot_after)
    after = read_sample(proc_root=proc, cgroup_root=cg)

    assert [row['identity'] for row in before['levels']] == [row['identity'] for row in after['levels']]
    assert all(row['identity'] is not None for row in before['levels'])
    report = compare_samples(before, after)
    for resource, rows in PRESSURE_BEFORE.items():
        for kind, value in rows.items():
            assert after['pressure'][resource][kind]['total_usec'] > value
            assert report['pressure_total_delta_usec'][resource][kind] == {'state': state, 'value': None}
    for key, value in VM_BEFORE.items():
        assert after['vmstat'][key] > value
        assert report['vmstat_delta'][key] == {'state': state, 'value': None}
    assert_private_paths_omitted(report, tmp_path)


def test_stable_boot_distinguishes_reset_missing_zero_and_usable_deltas(tmp_path):
    proc, cg, _ = fixture_tree(tmp_path)
    write_counters(proc, PRESSURE_BEFORE, VM_BEFORE, 123)
    before = read_sample(proc_root=proc, cgroup_root=cg)
    pressure = {resource: rows.copy() for resource, rows in PRESSURE_AFTER.items()}
    pressure['cpu']['some'] = 1  # reset
    del pressure['memory']['some']  # missing row
    pressure['io']['some'] = PRESSURE_BEFORE['io']['some']  # measured zero
    write_counters(proc, pressure, VM_AFTER, 123)
    after = read_sample(proc_root=proc, cgroup_root=cg)
    report = compare_samples(before, after)

    assert report['pressure_total_delta_usec'] == {
        'cpu': {'some': {'state': 'reset', 'value': None},
                'full': {'state': 'measured', 'value': 22}},
        'memory': {'some': {'state': 'unknown', 'value': None},
                   'full': {'state': 'measured', 'value': 44}},
        'io': {'some': {'state': 'measured', 'value': 0},
               'full': {'state': 'measured', 'value': 66}},
    }
    assert report['vmstat_delta'] == {
        'pswpin': {'state': 'measured', 'value': 7},
        'pswpout': {'state': 'measured', 'value': 9},
        'pgmajfault': {'state': 'measured', 'value': 13},
    }
    assert report['pressure']['io']['some']['total_usec'] == 500
    assert report['page_size_bytes'] > 0
    assert 'stalled_task_time' in report['counter_semantics']['pressure']
    assert 'swap_pages_and_major_faults' in report['counter_semantics']['vmstat']
    assert_private_paths_omitted(report, tmp_path)
