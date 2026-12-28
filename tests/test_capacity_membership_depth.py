"""Depth limits use disposable proc and cgroup fixtures only."""
import json
from pathlib import Path

import pytest

from jev_factorio import capacity_audit as audit
from test_capacity_audit import fixture_tree


def membership(proc, value):
    (proc / 'self' / 'cgroup').write_text('0::/' + value + '\n')


def test_exact_budget_includes_root(tmp_path, monkeypatch):
    proc, root, _ = fixture_tree(tmp_path)
    components = ['x'] * (audit.MAX_LEVELS - 1)
    leaf = root.joinpath(*components)
    leaf.mkdir(parents=True)
    membership(proc, '/'.join(components))
    monkeypatch.setattr(Path, 'parents', property(lambda self: (_ for _ in ()).throw(AssertionError('unbounded parents'))))
    sample = audit.read_sample(proc_root=proc, cgroup_root=root)
    assert len(sample['levels']) == audit.MAX_LEVELS
    assert sample['target_binding']['state'] == 'observed_stable'


@pytest.mark.parametrize('count', [audit.MAX_LEVELS, 20000])
def test_oversized_automatic_membership_rejected_before_path_operations(tmp_path, monkeypatch, count):
    proc, root, _ = fixture_tree(tmp_path)
    membership(proc, '/'.join(['x'] * count))
    resolve = Path.resolve
    seen = []

    def tracked(path, *args, **kwargs):
        seen.append(path)
        assert len(path.parts) < audit.MAX_LEVELS + len(root.parts)
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', tracked)
    monkeypatch.setattr(Path, 'parents', property(lambda self: (_ for _ in ()).throw(AssertionError('unbounded parents'))))
    with pytest.raises(ValueError, match='budget'):
        audit.read_sample(proc_root=proc, cgroup_root=root)
    assert seen == [root]


def test_oversized_membership_does_not_block_explicit_leaf(tmp_path):
    proc, root, leaf = fixture_tree(tmp_path)
    membership(proc, '/'.join(['private'] * 20000))
    first = audit.read_sample(proc_root=proc, cgroup_root=root, leaf=leaf)
    second = audit.read_sample(proc_root=proc, cgroup_root=root, leaf=leaf)
    report = audit.compare_samples(first, second)
    assert len(second['levels']) == 3
    assert second['target_binding']['state'] == 'unknown'
    assert second['affinity'] is None
    assert report['capacity']['scope'] == 'explicit_cgroup_not_bound_to_target'
    assert report['capacity']['visible_cpu_quota_ceiling'] == 2
    assert 'private' not in json.dumps(report)


def test_shallow_leaf_below_deep_fixture_root_and_containment(tmp_path, monkeypatch):
    proc, _, _ = fixture_tree(tmp_path)
    root = tmp_path.joinpath(*(['deep'] * 75))
    leaf = root / 'leaf'
    leaf.mkdir(parents=True)
    membership(proc, 'leaf')
    monkeypatch.setattr(Path, 'parents', property(lambda self: (_ for _ in ()).throw(AssertionError('unbounded parents'))))
    sample = audit.read_sample(proc_root=proc, cgroup_root=root)
    assert len(sample['levels']) == 2
    with pytest.raises(ValueError, match='outside'):
        audit.read_sample(proc_root=proc, cgroup_root=root, leaf=tmp_path)
    (root / 'escape').symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match='outside'):
        audit.read_sample(proc_root=proc, cgroup_root=root, leaf=root / 'escape')


def test_resolved_symlink_depth_is_bounded(tmp_path, monkeypatch):
    proc, root, _ = fixture_tree(tmp_path)
    target = root.joinpath(*(['x'] * audit.MAX_LEVELS))
    target.mkdir(parents=True)
    (root / 'alias').symlink_to(target, target_is_directory=True)
    membership(proc, 'alias')
    original_parent = Path.parent.fget
    walked = []

    def parent(path):
        walked.append(path)
        return original_parent(path)

    monkeypatch.setattr(Path, 'parent', property(parent))
    with pytest.raises(ValueError, match='budget'):
        audit.read_sample(proc_root=proc, cgroup_root=root)
    assert len(walked) == audit.MAX_LEVELS


def test_membership_grows_during_sample_invalidates_binding(tmp_path, monkeypatch):
    proc, root, leaf = fixture_tree(tmp_path)
    original = audit._text

    def read(path):
        result = original(path)
        if path == leaf / 'cpu.max':
            membership(proc, '/'.join(['x'] * 20000))
        return result

    monkeypatch.setattr(audit, '_text', read)
    sample = audit.read_sample(proc_root=proc, cgroup_root=root)
    assert sample['levels'] == []
    assert sample['affinity'] is None
    assert sample['target_binding']['state'] == 'unknown'
