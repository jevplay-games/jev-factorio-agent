"""Process affinity is independent from visible cgroup capacity bounds."""
import pytest

from jev_factorio.capacity_audit import compare_samples, parse_cpu_set, read_sample


@pytest.fixture
def trees(tmp_path):
    proc = tmp_path / 'proc'
    root = tmp_path / 'cgroup'
    leaf = root / 'parent' / 'leaf'
    (proc / 'self').mkdir(parents=True)
    leaf.mkdir(parents=True)
    (proc / 'self' / 'cgroup').write_text('0::/parent/leaf\n')
    for path in (root, root / 'parent', leaf):
        (path / 'cpu.max').write_text('max 100000\n')
    return proc, root, leaf


@pytest.mark.parametrize(('status', 'expected_affinity', 'expected_count'), [
    ('Name:\ttest\n', None, None),
    ('Cpus_allowed_list:\n', None, None),
    ('Cpus_allowed_list:\t   \t\n', None, None),
    ('Cpus_allowed_list:\t0-\n', None, None),
    ('Cpus_allowed_list:\t0\nCpus_allowed_list:\t0\n', None, None),
    ('Cpus_allowed_list:\t0\nCpus_allowed_list:\t\n', None, None),
    ('Cpus_allowed_list:\t0\n', {0}, 1),
    ('Cpus_allowed_list:\t0-3\n', {0, 1, 2, 3}, 4),
])
@pytest.mark.parametrize(('cpuset', 'quota', 'intersection', 'upper'), [
    (None, None, None, None),
    ('0-2', None, 3, 3),
    (None, '200000 100000', None, 2),
    ('0-2', '200000 100000', 3, 2),
])
def test_process_affinity_and_independent_cgroup_bounds(
        trees, status, expected_affinity, expected_count, cpuset, quota, intersection, upper):
    proc, root, leaf = trees
    (proc / 'self' / 'status').write_text(status)
    if cpuset is not None:
        (root / 'parent' / 'cpuset.cpus.effective').write_text(cpuset)
    if quota is not None:
        (root / 'parent' / 'cpu.max').write_text(quota + '\n')
    before_files = {p: p.read_bytes() for p in proc.parent.rglob('*') if p.is_file()}
    before = read_sample(proc_root=proc, cgroup_root=root)
    after = read_sample(proc_root=proc, cgroup_root=root)
    report = compare_samples(before, after)
    capacity = report['capacity']
    assert before['affinity'] == after['affinity'] == expected_affinity
    assert capacity['affinity_cpu_count'] == expected_count
    eligible = expected_affinity
    if cpuset is not None:
        eligible = set(range(3)) if eligible is None else eligible & set(range(3))
    expected_intersection = len(eligible) if eligible is not None else intersection
    expected_upper = min(expected_intersection, upper) if expected_intersection is not None and upper is not None else (
        expected_intersection if expected_intersection is not None else upper)
    assert capacity['visible_cpuset_intersection_count'] == expected_intersection
    assert capacity['visible_cpu_capacity_upper_bound'] == expected_upper
    assert capacity['visible_cpu_quota_ceiling'] == (2 if quota else None)
    assert capacity['restricting_quota_levels'] == ([1] if quota else [])
    assert capacity['host_capacity'] == 'unknown'
    assert report['infrastructure_changed'] is False
    assert before_files == {p: p.read_bytes() for p in proc.parent.rglob('*') if p.is_file()}


def test_general_cpu_set_parser_keeps_empty_sets():
    assert parse_cpu_set('') == set()
    assert parse_cpu_set(' \t\n') == set()
