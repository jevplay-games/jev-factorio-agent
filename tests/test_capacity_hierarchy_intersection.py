"""Placement and quota interaction in a disposable cgroup-v2 hierarchy."""

import pytest

from jev_factorio.capacity_audit import compare_samples, read_sample


def make_tree(tmp_path, affinity):
    proc = tmp_path / 'proc'
    root = tmp_path / 'cgroup'
    leaf = root / 'outer' / 'middle' / 'inner' / 'leaf'
    (proc / 'self').mkdir(parents=True)
    leaf.mkdir(parents=True)
    (proc / 'self' / 'cgroup').write_text('0::/outer/middle/inner/leaf\n')
    (proc / 'self' / 'status').write_text(f'Cpus_allowed_list:\t{affinity}\n')
    (proc / 'stat').write_text('cpu 100 20 30 40 5 6 7 8 9 10\nbtime 123\n')

    # All sets overlap but their intersection is smaller than every set.
    # The missing middle quota leaves the visible hierarchy incomplete.
    levels = [
        (leaf, 'max 100000', '0-4'),
        (leaf.parent, '150000 100000', '1-5'),
        (leaf.parent.parent, None, '0-3,5'),
        (leaf.parent.parent.parent, '300000 200000', '0-3,6'),
        (root, '400000 100000', '0-7'),
    ]
    for ordinal, (path, quota, cpus) in enumerate(levels):
        if quota is not None:
            (path / 'cpu.max').write_text(quota + '\n')
        (path / 'cpuset.cpus.effective').write_text(cpus + '\n')
        (path / 'cpu.stat').write_text(f'usage_usec {1000 * (ordinal + 1)}\n')
    return proc, root, levels


@pytest.mark.parametrize(
    ('affinity', 'affinity_count', 'eligible', 'upper_bound'),
    [
        ('0,2-4,7', 5, 2, 1.5),  # CPUs 2,3; quota is tighter.
        ('0,2,4,7', 4, 1, 1),  # CPU 2; placement is tighter.
    ],
)
def test_intersection_and_tied_ancestor_quotas(tmp_path, affinity, affinity_count, eligible, upper_bound):
    proc, root, levels = make_tree(tmp_path, affinity)
    before = read_sample(proc_root=proc, cgroup_root=root)
    for ordinal, (path, _, _) in enumerate(levels):
        (path / 'cpu.stat').write_text(f'usage_usec {1000 * (ordinal + 1) + 10 * (ordinal + 1)}\n')
    after = read_sample(proc_root=proc, cgroup_root=root)
    report = compare_samples(before, after)

    assert before['target_binding']['state'] == after['target_binding']['state'] == 'observed_stable'
    capacity = report['capacity']
    assert capacity['scope'] == 'observed_target_membership'
    assert capacity['affinity_cpu_count'] == affinity_count
    assert capacity['visible_cpuset_intersection_count'] == eligible
    assert capacity['visible_cpu_quota_ceiling'] == 1.5
    assert capacity['visible_cpu_capacity_upper_bound'] == upper_bound
    assert capacity['restricting_quota_levels'] == [1, 3]
    assert capacity['visible_quota_hierarchy_complete'] is False
    assert capacity['host_capacity'] == 'unknown'
    assert [row['level'] for row in report['levels']] == [0, 1, 2, 3, 4]
    assert [row['cpu_max']['state'] for row in report['levels']] == [
        'unlimited', 'finite', 'unknown', 'finite', 'finite'
    ]
    assert [row['cpu_stat_delta']['usage_usec'] for row in report['levels']] == [
        {'state': 'measured', 'value': value} for value in (10, 20, 30, 40, 50)
    ]
    assert report['counter_semantics']['cpu_stat'] == 'per_level_never_sum_ancestor_and_child_counters'
