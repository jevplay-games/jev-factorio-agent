"""Command-level accounting with partial child counters and a throttled parent."""
import json

from jev_factorio import capacity_audit as audit
from test_capacity_audit import fixture_tree


def test_command_preserves_partial_child_and_independent_parent_accounting(
        tmp_path, monkeypatch, capsys):
    proc, cg, leaf = fixture_tree(tmp_path)
    parent = cg / 'vm'
    (parent / 'cpu.stat').write_text(
        'usage_usec 200\nnr_periods 20\nnr_throttled 10\nthrottled_usec 100\n')
    # Sample and per-level read brackets have deliberately different midpoints.
    ticks = iter([0, 10, 20, 30, 50, 60, 90, 100,
                  1_000_000_000, 1_000_000_100, 1_000_000_140,
                  1_000_000_200, 1_000_000_260, 1_000_000_300,
                  1_000_000_380, 1_000_000_400])
    monkeypatch.setattr(audit.time, 'monotonic_ns', lambda: next(ticks))
    monkeypatch.setattr(audit.os, 'sysconf', lambda name: 4096)
    sleeps = []

    def advance(seconds):
        sleeps.append(seconds)
        # Reset usage, omit nr_periods, retain nr_throttled, advance throttled time.
        (leaf / 'cpu.stat').write_text(
            'usage_usec 3\nnr_throttled 5\nthrottled_usec 180\n')
        (parent / 'cpu.stat').write_text(
            'usage_usec 700\nnr_periods 27\nnr_throttled 16\n'
            'throttled_usec 2500100\n')

    monkeypatch.setattr(audit.time, 'sleep', advance)
    audit.main(['--proc-root', str(proc), '--cgroup-root', str(cg),
                '--seconds', '0.25'])
    output = capsys.readouterr()
    assert output.err == ''
    report = json.loads(output.out)
    assert sleeps == [0.25]
    assert report['elapsed_ns'] == 1_000_000_150
    levels = report['levels']
    assert [row['level'] for row in levels] == [0, 1, 2]
    assert [row['elapsed_ns'] for row in levels] == [
        1_000_000_105, 1_000_000_190, 1_000_000_265]
    child = levels[0]['cpu_stat_delta']
    assert child['usage_usec'] == {'state': 'reset', 'value': None}
    assert child['nr_periods'] == {'state': 'unknown', 'value': None}
    assert child['nr_throttled'] == {'state': 'measured', 'value': 0}
    assert child['throttled_usec'] == {'state': 'measured', 'value': 100}
    parent_delta = levels[1]['cpu_stat_delta']
    assert parent_delta['usage_usec'] == {'state': 'measured', 'value': 500}
    assert parent_delta['nr_periods'] == {'state': 'measured', 'value': 7}
    assert parent_delta['nr_throttled'] == {'state': 'measured', 'value': 6}
    assert parent_delta['throttled_usec'] == {'state': 'measured', 'value': 2_500_000}
    assert parent_delta['throttled_usec']['value'] * 1000 > levels[1]['elapsed_ns']
    assert levels[2]['cpu_stat_delta']['throttled_usec'] == {'state': 'measured', 'value': 0}
    assert report['capacity']['visible_cpu_quota_ceiling'] == 2
    assert report['capacity']['restricting_quota_levels'] == [1]
    assert levels[0]['cpu_max']['state'] == 'unlimited'
    assert levels[1]['cpu_max']['state'] == 'finite'
    assert report['counter_semantics']['cpu_stat'] == 'per_level_never_sum_ancestor_and_child_counters'
    assert report['counter_semantics']['throttled_usec'] == 'accounting_not_wall_percentage'

    def keys(value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield key
                yield from keys(item)
        elif isinstance(value, list):
            for item in value:
                yield from keys(item)

    assert not any('throttl' in key and ('percent' in key or 'ratio' in key)
                   for key in keys(report))
