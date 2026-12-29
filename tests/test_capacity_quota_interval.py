"""Synthetic endpoint comparisons for visible cgroup CPU quota settings."""
from copy import deepcopy

import pytest

from jev_factorio import capacity_audit as audit
from test_capacity_audit import fixture_tree


def samples(tmp_path):
    proc, cg, leaf = fixture_tree(tmp_path)
    before = audit.read_sample(proc_root=proc, cgroup_root=cg)
    return proc, cg, leaf, before


def compare_after(proc, cg, before):
    return audit.compare_samples(before, audit.read_sample(proc_root=proc, cgroup_root=cg))


def test_changed_ancestor_quota_keeps_counter_delta(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)
    ancestor = leaf.parent / 'cpu.max'
    ancestor.write_text('300000 100000\n')
    (leaf.parent / 'cpu.stat').write_text('usage_usec 175\n')

    report = compare_after(proc, cg, before)

    assert report['levels'][1]['cpu_max_interval'] == {
        'state': 'changed', 'reason': None,
        'before': {'state': 'finite', 'quota_us': 200000, 'period_us': 100000},
        'after': {'state': 'finite', 'quota_us': 300000, 'period_us': 100000},
    }
    assert report['levels'][1]['cpu_max']['cpu_equivalents'] == 3
    assert report['levels'][1]['cpu_stat_delta']['usage_usec'] == {
        'state': 'measured', 'value': 75}


@pytest.mark.parametrize(('start', 'end'), [
    ('max 100000', '200000 100000'),
    ('200000 100000', 'max 100000'),
])
def test_unlimited_transition_is_changed(tmp_path, start, end):
    proc, cg, leaf, before = samples(tmp_path)
    (leaf / 'cpu.max').write_text(start + '\n')
    before = audit.read_sample(proc_root=proc, cgroup_root=cg)
    (leaf / 'cpu.max').write_text(end + '\n')

    interval = compare_after(proc, cg, before)['levels'][0]['cpu_max_interval']

    assert interval['state'] == 'changed'
    assert interval['before']['state'] != interval['after']['state']


def test_equal_ratios_with_different_periods_are_changed(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)
    (leaf / 'cpu.max').write_text('200000 100000\n')
    before = audit.read_sample(proc_root=proc, cgroup_root=cg)
    (leaf / 'cpu.max').write_text('400000 200000\n')

    interval = compare_after(proc, cg, before)['levels'][0]['cpu_max_interval']

    assert interval['state'] == 'changed'
    assert interval['before']['quota_us'] == 200000
    assert interval['after']['quota_us'] == 400000
    assert interval['before']['period_us'] == 100000
    assert interval['after']['period_us'] == 200000


def test_missing_prior_level_is_unavailable(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)
    before['levels'] = [row for row in before['levels'] if row['level'] != 1]

    interval = compare_after(proc, cg, before)['levels'][1]['cpu_max_interval']

    assert interval['state'] == 'unavailable'
    assert interval['reason'] == 'missing_prior'
    assert interval['before'] == {'state': 'unknown'}


def test_unknown_boot_evidence_makes_interval_unavailable(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)
    before = deepcopy(before)
    before['proc_stat']['boot_epoch'] = None
    (leaf / 'cpu.max').write_text('300000 100000\n')

    interval = compare_after(proc, cg, before)['levels'][0]['cpu_max_interval']

    assert interval['state'] == 'unavailable'
    assert interval['reason'] == 'boot_unknown'


def test_stable_quota_endpoints_are_equal_observations(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)

    interval = compare_after(proc, cg, before)['levels'][0]['cpu_max_interval']

    assert interval['state'] == 'observed_equal'
    assert interval['reason'] is None
    assert interval['before'] == interval['after']


def test_changed_boot_makes_interval_unavailable(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)
    before = deepcopy(before)
    before['proc_stat']['boot_epoch'] = 122
    (leaf / 'cpu.max').write_text('300000 100000\n')

    interval = compare_after(proc, cg, before)['levels'][0]['cpu_max_interval']

    assert interval['state'] == 'unavailable'
    assert interval['reason'] == 'boot_changed'


def test_replaced_level_makes_interval_unavailable(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)
    before = deepcopy(before)
    before['levels'][0]['identity'] = (999, 999)

    interval = compare_after(proc, cg, before)['levels'][0]['cpu_max_interval']

    assert interval['state'] == 'unavailable'
    assert interval['reason'] == 'level_replaced'


def test_missing_prior_identity_makes_interval_unavailable(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)
    before = deepcopy(before)
    before['levels'][0]['identity'] = None

    interval = compare_after(proc, cg, before)['levels'][0]['cpu_max_interval']

    assert interval['state'] == 'unavailable'
    assert interval['reason'] == 'level_identity_unknown'


def test_unknown_quota_endpoint_makes_interval_unavailable(tmp_path):
    proc, cg, leaf, before = samples(tmp_path)
    (leaf / 'cpu.max').write_text('malformed quota\n')

    interval = compare_after(proc, cg, before)['levels'][0]['cpu_max_interval']

    assert interval['state'] == 'unavailable'
    assert interval['reason'] == 'unknown_limit'
    assert interval['after'] == {'state': 'unknown'}
