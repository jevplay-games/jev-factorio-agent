"""Exercise the capacity audit command against a private, deterministic fixture."""
import itertools
import json

import pytest

from jev_factorio import capacity_audit as audit
from test_capacity_audit import fixture_tree


def limits(cgroup_root):
    return {path.relative_to(cgroup_root): path.read_bytes()
            for name in ('cpu.max', 'memory.max', 'cpuset.cpus.effective')
            for path in cgroup_root.rglob(name)}


def test_command_emits_sampled_hierarchy_and_sanitized_accounting(tmp_path, monkeypatch, capsys):
    proc, cg, leaf = fixture_tree(tmp_path / 'PRIVATE_PATH')
    pid = '987654321'
    (proc / 'self').rename(proc / pid)
    (proc / 'pressure' / 'io').unlink()
    before_limits = limits(cg)
    ticks = itertools.count(1_000_000_000, 1_000_000)
    monkeypatch.setattr(audit.time, 'monotonic_ns', lambda: next(ticks))
    monkeypatch.setattr(audit.os, 'sysconf', lambda name: 4096)
    sleeps = []

    def advance(seconds):
        sleeps.append(seconds)
        for path, usage, periods, throttled, throttle_time in (
                (leaf, 150, 13, 6, 100),
                (cg / 'vm', 250, 15, 9, 170),
                (cg, 300, 16, 5, 80)):
            (path / 'cpu.stat').write_text(
                f'usage_usec {usage}\nnr_periods {periods}\n'
                f'nr_throttled {throttled}\nthrottled_usec {throttle_time}\n')
        # Inventory is sparse and out of order: count observed rows, not the
        # largest CPU ID plus one. The aggregate counters remain independent.
        (proc / 'stat').write_text(
            'cpu 110 22 33 44 6 7 8 13 19 20\n'
            'cpu7 20 4 6 8 0 0 0 2 0 0\n'
            'cpu2 10 2 3 4 0 0 0 1 0 0\n'
            'btime 123\n')
        (proc / 'vmstat').write_text('pswpin 13\npswpout 7\npgmajfault 24\n')

    monkeypatch.setattr(audit.time, 'sleep', advance)
    audit.main(['--proc-root', str(proc), '--cgroup-root', str(cg),
                '--pid', pid, '--seconds', '0.25'])
    output = capsys.readouterr()
    assert not output.err
    report = json.loads(output.out)
    assert sleeps == [0.25]
    assert report['elapsed_ns'] > 0
    assert report['clock'] == 'monotonic_ns'
    assert report['capacity']['visible_cpu_quota_ceiling'] == 2
    assert report['capacity']['restricting_quota_levels'] == [1]
    assert report['capacity']['advertised_cpu_count'] == 2
    assert report['capacity']['host_capacity'] == 'unknown'
    assert [row['cpu_max']['state'] for row in report['levels']] == ['unlimited', 'finite', 'unlimited']
    assert [row['cpu_stat_delta']['nr_throttled']['value'] for row in report['levels']] == [1, 4, 0]
    assert [row['cpu_stat_delta']['throttled_usec']['value'] for row in report['levels']] == [20, 90, 0]
    assert report['counter_semantics']['cpu_stat'] == 'per_level_never_sum_ancestor_and_child_counters'
    assert report['proc_cpu_delta']['total_ticks'] == {'state': 'measured', 'value': 27}
    assert report['proc_cpu_delta']['steal_ticks'] == {'state': 'measured', 'value': 5}
    assert report['steal_fraction_of_accounting_ticks'] == pytest.approx(5 / 27)
    assert report['vmstat_delta']['pswpin'] == {'state': 'measured', 'value': 3}
    assert report['vmstat_delta']['pswpout'] == {'state': 'measured', 'value': 2}
    assert report['vmstat_delta']['pgmajfault'] == {'state': 'measured', 'value': 4}
    assert report['page_size_bytes'] == 4096
    assert 'swap_pages' in report['counter_semantics']['vmstat']
    assert report['pressure']['io'] is None
    assert report['pressure_total_delta_usec']['io']['some'] == {'state': 'unknown', 'value': None}
    assert report['pressure_total_delta_usec']['io']['full'] == {'state': 'unknown', 'value': None}
    assert report['target_binding']['selection'] == 'automatic'
    assert report['infrastructure_changed'] is False
    assert all(secret not in output.out for secret in (str(tmp_path), 'PRIVATE', '/vm/', pid))
    assert limits(cg) == before_limits


@pytest.mark.parametrize('inventory', [
    '',
    'cpu0 10 2 3 4 0 0 0 nope\n',
])
def test_command_reports_unknown_advertised_count_for_absent_or_invalid_rows(
        tmp_path, monkeypatch, capsys, inventory):
    proc, cg, _ = fixture_tree(tmp_path)
    ticks = itertools.count(1_000_000_000, 1_000_000)
    monkeypatch.setattr(audit.time, 'monotonic_ns', lambda: next(ticks))
    monkeypatch.setattr(audit.time, 'sleep', lambda seconds: (proc / 'stat').write_text(
        'cpu 110 22 33 44 6 7 8 13 19 20\n' + inventory + 'btime 123\n'))

    audit.main(['--proc-root', str(proc), '--cgroup-root', str(cg), '--seconds', '0.25'])

    output = capsys.readouterr()
    assert output.err == ''
    report = json.loads(output.out)
    assert report['capacity']['advertised_cpu_count'] is None
    # Malformed inventory does not discard valid aggregate accounting or the
    # independently observed ancestor quota.
    assert report['proc_cpu_delta']['total_ticks'] == {'state': 'measured', 'value': 27}
    assert report['capacity']['visible_cpu_quota_ceiling'] == 2
    assert str(tmp_path) not in output.out and '/vm/' not in output.out


def test_explicit_unbound_leaf_reports_its_scope(tmp_path, monkeypatch, capsys):
    proc, cg, leaf = fixture_tree(tmp_path)
    before_limits = limits(cg)
    ticks = itertools.count(1_000_000_000, 1_000_000)
    monkeypatch.setattr(audit.time, 'monotonic_ns', lambda: next(ticks))
    monkeypatch.setattr(audit.time, 'sleep', lambda seconds: None)
    audit.main(['--proc-root', str(proc), '--cgroup-root', str(cg),
                '--leaf', str(leaf.parent), '--seconds', '1'])
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert output.err == ''
    assert report['target_binding']['selection'] == 'explicit_leaf'
    assert report['target_binding']['state'] == 'explicit_unbound'
    assert report['target_binding']['pid_reuse_checked'] is False
    assert report['capacity']['scope'] == 'explicit_cgroup_not_bound_to_target'
    assert report['capacity']['affinity_cpu_count'] is None
    assert report['levels'][0]['cpu_max']['state'] == 'finite'
    assert str(tmp_path) not in output.out and '/vm/' not in output.out and 'PRIVATE' not in output.out
    assert limits(cg) == before_limits


@pytest.mark.parametrize('duration', ['0', '-1', '0.009', '60.1', 'nan', 'inf', 'bad'])
def test_invalid_duration_rejected_without_report_or_mutation(tmp_path, monkeypatch, capsys, duration):
    proc, cg, _ = fixture_tree(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    monkeypatch.setattr(audit.time, 'sleep', lambda _: pytest.fail('invalid duration slept'))
    with pytest.raises(SystemExit) as exc:
        audit.main(['--proc-root', str(proc), '--cgroup-root', str(cg), '--seconds', duration])
    output = capsys.readouterr()
    assert exc.value.code == 2
    assert output.out == ''
    assert 'error:' in output.err
    assert before == {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}


def test_foreign_leaf_rejected_without_report_or_mutation(tmp_path, monkeypatch, capsys):
    proc, cg, _ = fixture_tree(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    monkeypatch.setattr(audit.time, 'sleep', lambda _: pytest.fail('invalid leaf slept'))
    with pytest.raises(SystemExit) as exc:
        audit.main(['--proc-root', str(proc), '--cgroup-root', str(cg),
                    '--leaf', str(tmp_path), '--seconds', '1'])
    output = capsys.readouterr()
    assert exc.value.code == 2
    assert output.out == ''
    assert 'Cannot audit' in output.err
    assert str(tmp_path) not in output.err
    assert before == {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
