"""Interval membership evidence uses disposable proc and cgroup trees."""
import json
import shutil

import pytest

from jev_factorio import capacity_audit as audit
from test_capacity_audit import fixture_tree


def sample(proc, cg, **kwargs):
    return audit.read_sample(proc_root=proc, cgroup_root=cg, **kwargs)


def test_sibling_move_preserves_shared_ancestor_accounting(tmp_path):
    proc, cg, leaf = fixture_tree(tmp_path)
    sibling = leaf.parent / 'sibling'
    shutil.copytree(leaf, sibling)
    before = sample(proc, cg)
    (proc / 'self' / 'cgroup').write_text('0::/vm/sibling\n')
    (leaf.parent / 'cpu.stat').write_text('usage_usec 150\n')
    after = sample(proc, cg)
    report = audit.compare_samples(before, after)
    assert report['target_binding']['state'] == 'observed_stable'
    assert report['interval_target_binding']['state'] == 'changed'
    assert report['levels'][0]['cpu_stat_delta']['usage_usec']['state'] == 'epoch_changed'
    assert report['levels'][1]['cpu_stat_delta']['usage_usec'] == {'state': 'measured', 'value': 50}
    assert report['capacity']['scope'] == 'observed_target_membership'
    assert report['capacity']['visible_cpu_quota_ceiling'] == 2
    payload = json.dumps(report)
    for private in (str(tmp_path), '/vm/', 'sibling', 'identity', 'boot_epoch', str(leaf.stat().st_ino)):
        assert private not in payload


def test_recreated_leaf_is_changed(tmp_path):
    proc, cg, leaf = fixture_tree(tmp_path)
    before = sample(proc, cg)
    leaf.rename(leaf.parent / 'old')
    shutil.copytree(leaf.parent / 'old', leaf)
    after = sample(proc, cg)
    report = audit.compare_samples(before, after)
    assert report['interval_target_binding']['state'] == 'changed'
    assert report['levels'][1]['cpu_stat_delta']['usage_usec']['state'] == 'measured'


def test_unchanged_leaf_has_bounded_observed_continuity(tmp_path):
    proc, cg, _ = fixture_tree(tmp_path)
    report = audit.compare_samples(sample(proc, cg), sample(proc, cg))
    assert report['interval_target_binding']['state'] == 'observed_stable'
    assert report['interval_target_binding']['pid_reuse_checked'] is False


def test_missing_first_binding_is_unknown_with_final_view_intact(tmp_path):
    proc, cg, _ = fixture_tree(tmp_path)
    membership = proc / 'self' / 'cgroup'
    membership.unlink()
    before = sample(proc, cg)
    membership.write_text('0::/vm/agent\n')
    report = audit.compare_samples(before, sample(proc, cg))
    assert report['interval_target_binding']['state'] == 'unknown'
    assert report['capacity']['scope'] == 'observed_target_membership'
    assert report['capacity']['visible_cpu_quota_ceiling'] == 2


def test_explicit_unbound_does_not_claim_target_continuity(tmp_path):
    proc, cg, leaf = fixture_tree(tmp_path)
    (proc / 'self' / 'cgroup').write_text('0::/other\n')
    report = audit.compare_samples(sample(proc, cg, leaf=leaf), sample(proc, cg, leaf=leaf))
    assert report['interval_target_binding']['state'] == 'explicit_unbound'
    assert report['levels'][1]['cpu_stat_delta']['usage_usec']['state'] == 'measured'
    assert report['capacity']['scope'] == 'explicit_cgroup_not_bound_to_target'


@pytest.mark.parametrize('bound_first', [True, False])
@pytest.mark.parametrize('evidence', ['matching', 'missing_boot', 'missing_identity', 'different_identity'])
def test_explicit_leaf_transition_requires_matching_evidence(tmp_path, bound_first, evidence):
    proc, cg, leaf = fixture_tree(tmp_path)
    membership = proc / 'self' / 'cgroup'
    membership.write_text('0::/vm/agent\n' if bound_first else '0::/other\n')
    before = sample(proc, cg, leaf=leaf)
    membership.write_text('0::/other\n' if bound_first else '0::/vm/agent\n')
    after = sample(proc, cg, leaf=leaf)
    if evidence == 'missing_boot':
        before['proc_stat']['boot_epoch'] = None
    elif evidence == 'missing_identity':
        before['levels'][0]['identity'] = None
    elif evidence == 'different_identity':
        before['levels'][0]['identity'] = (999999, 999999)
    report = audit.compare_samples(before, after)
    assert report['interval_target_binding']['state'] == (
        'changed' if evidence == 'matching' else 'explicit_unbound')


@pytest.mark.parametrize('mutation', ['legacy', 'selection', 'missing_identity', 'missing_boot', 'changed_boot', 'changed_binding', 'metadata'])
def test_unqualified_or_changed_interval_evidence(tmp_path, mutation):
    proc, cg, _ = fixture_tree(tmp_path)
    before = sample(proc, cg)
    after = sample(proc, cg)
    expected = 'unknown'
    if mutation == 'legacy':
        before.pop('target_binding')
    elif mutation == 'selection':
        before['target_binding']['selection'] = 'explicit_leaf'
    elif mutation == 'missing_identity':
        before['levels'][0]['identity'] = None
    elif mutation == 'missing_boot':
        before['proc_stat']['boot_epoch'] = None
    elif mutation == 'changed_boot':
        after['proc_stat']['boot_epoch'] += 1
        expected = 'epoch_changed'
    elif mutation == 'changed_binding':
        before['target_binding']['state'] = 'changed'
        expected = 'changed'
    else:
        before['target_binding'] = {'state': '/private/state', 'selection': '/private/selection', 'secret': '/private/metadata'}
    report = audit.compare_samples(before, after)
    assert report['interval_target_binding']['state'] == expected
    assert '/private/' not in json.dumps(report)


def test_over_budget_first_membership_leaves_explicit_interval_unknown(tmp_path):
    proc, cg, leaf = fixture_tree(tmp_path)
    membership = proc / 'self' / 'cgroup'
    membership.write_text('0::/' + '/'.join(['x'] * audit.MAX_LEVELS) + '\n')
    before = sample(proc, cg, leaf=leaf)
    membership.write_text('0::/vm/agent\n')
    report = audit.compare_samples(before, sample(proc, cg, leaf=leaf))
    assert report['interval_target_binding']['state'] == 'unknown'
    assert report['target_binding']['state'] == 'observed_stable'
    assert report['capacity']['scope'] == 'observed_target_membership'
    assert report['levels'][1]['cpu_stat_delta']['usage_usec']['state'] == 'measured'
