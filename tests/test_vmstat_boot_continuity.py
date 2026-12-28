"""VM accounting continuity using only disposable proc and cgroup fixtures."""
import json

import pytest

from jev_factorio import capacity_audit as audit
from test_capacity_audit import fixture_tree


def write_stat(proc, boot):
    text = 'cpu 100 20 30 40 5 6 7 8 9 10\ncpu0 0\n'
    if boot is not None:
        text += f'btime {boot}\n'
    (proc / 'stat').write_text(text)


def write_vmstat(proc, counters):
    (proc / 'vmstat').write_text(''.join(
        f'{name} {value}\n' for name, value in counters.items()
    ))


def sample_pair(tmp_path, monkeypatch, before_boot, after_boot, after_counters):
    proc, cg, _ = fixture_tree(tmp_path / 'PRIVATE_FIXTURE')
    monkeypatch.setattr(audit.os, 'sysconf', lambda name: 4096)
    write_stat(proc, before_boot)
    before = audit.read_sample(proc_root=proc, cgroup_root=cg)
    write_stat(proc, after_boot)
    write_vmstat(proc, after_counters)
    after = audit.read_sample(proc_root=proc, cgroup_root=cg)
    report = audit.compare_samples(before, after)
    assert report['page_size_bytes'] == 4096
    assert report['counter_semantics']['vmstat'] == (
        'system_wide_swap_pages_and_major_faults_not_attributed_to_one_process'
    )
    serialized = json.dumps(report, allow_nan=False)
    for private in (str(tmp_path), 'PRIVATE', '/vm/', 'boot_epoch',
                    '123456789', '987654321'):
        assert private not in serialized
    return report['vmstat_delta']


INCREASED = {'pswpin': 13, 'pswpout': 7, 'pgmajfault': 24}


def test_boot_change_invalidates_all_increasing_vm_counters(tmp_path, monkeypatch):
    delta = sample_pair(tmp_path, monkeypatch, 123456789, 987654321, INCREASED)
    assert delta == {name: {'state': 'epoch_changed', 'value': None}
                     for name in INCREASED}


@pytest.mark.parametrize('before_boot,after_boot', [
    (None, 123456789),
    (123456789, None),
])
def test_missing_boot_at_either_endpoint_is_unknown(
        tmp_path, monkeypatch, before_boot, after_boot):
    delta = sample_pair(tmp_path, monkeypatch, before_boot, after_boot, INCREASED)
    assert delta == {name: {'state': 'unknown', 'value': None}
                     for name in INCREASED}


def test_stable_boot_distinguishes_reset_missing_and_measured_zero(tmp_path, monkeypatch):
    delta = sample_pair(tmp_path, monkeypatch, 123456789, 123456789,
                        {'pswpin': 1, 'pswpout': 5})
    assert delta == {
        'pswpin': {'state': 'reset', 'value': None},
        'pswpout': {'state': 'measured', 'value': 0},
        'pgmajfault': {'state': 'unknown', 'value': None},
    }


def test_stable_boot_reports_positive_page_and_fault_deltas(tmp_path, monkeypatch):
    delta = sample_pair(tmp_path, monkeypatch, 123456789, 123456789, INCREASED)
    assert delta == {
        'pswpin': {'state': 'measured', 'value': 3},
        'pswpout': {'state': 'measured', 'value': 2},
        'pgmajfault': {'state': 'measured', 'value': 4},
    }
