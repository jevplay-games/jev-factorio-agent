"""Synthetic aggregate proc-stat intervals; reports must not expose CPU identities."""
import json
import pytest

from jev_factorio.capacity_audit import read_sample, compare_samples


def proc_tree(tmp_path, values, boot=123):
    proc = tmp_path / 'proc'
    cg = tmp_path / 'cgroup'
    leaf = cg / 'scope'
    (proc / 'self').mkdir(parents=True)
    (proc / 'pressure').mkdir()
    leaf.mkdir(parents=True)
    (proc / 'self' / 'cgroup').write_text('0::/scope\n')
    (proc / 'self' / 'status').write_text('Cpus_allowed_list:\t0-1\n')
    (proc / 'stat').write_text('cpu ' + ' '.join(map(str, values)) + f'\ncpu314 ' + ' '.join(map(str, values[:8])) + f'\nbtime {boot}\n')
    (proc / 'meminfo').write_text('MemTotal: 8192 kB\nMemAvailable: 4096 kB\n')
    (proc / 'vmstat').write_text('pswpin 0\npswpout 0\npgmajfault 0\n')
    for resource in ('cpu', 'memory', 'io'):
        (proc / 'pressure' / resource).write_text(
            'some avg10=0 avg60=0 avg300=0 total=0\nfull avg10=0 avg60=0 avg300=0 total=0\n')
    for path in (cg, leaf):
        (path / 'cpu.max').write_text('200000 100000\n')
        (path / 'cpuset.cpus.effective').write_text('0-1\n')
        (path / 'memory.max').write_text('max\n')
        (path / 'memory.current').write_text('0\n')
        (path / 'cpu.stat').write_text('usage_usec 0\nnr_periods 0\nnr_throttled 0\nthrottled_usec 0\n')
    return proc, cg


def sample(proc, cg):
    return read_sample(proc_root=proc, cgroup_root=cg)


def interval(tmp_path, first, last, *, first_boot=123, last_boot=123):
    proc, cg = proc_tree(tmp_path, first, first_boot)
    before = sample(proc, cg)
    (proc / 'stat').write_text('cpu ' + ' '.join(map(str, last)) + f'\ncpu314 ' + ' '.join(map(str, last[:8])) + f'\nbtime {last_boot}\n')
    after = sample(proc, cg)
    return before, after, compare_samples(before, after)


def test_component_drop_invalidates_ratio_even_when_total_grows(tmp_path):
    # User grows by more than idle falls, masking the decrease in the sum.
    before, after, report = interval(tmp_path, [100, 10, 20, 100, 0, 0, 0, 5],
                                    [140, 10, 20, 90, 0, 0, 0, 6])
    assert report['proc_cpu_delta']['total_ticks'] == {'state': 'reset', 'value': None}
    assert report['proc_cpu_delta']['steal_ticks']['value'] == 1
    assert report['steal_fraction_of_accounting_ticks'] is None
    rendered = json.dumps(report)
    assert 'proc_cpu_ids' not in rendered
    assert 'cpu314' not in rendered


def test_iowait_drop_invalidates_ratio_when_other_components_rise(tmp_path):
    _, _, report = interval(tmp_path, [100, 10, 20, 100, 8, 0, 0, 5],
                            [105, 10, 20, 102, 7, 0, 0, 6])
    assert report['proc_cpu_delta']['total_ticks'] == {'state': 'reset', 'value': None}
    assert report['steal_fraction_of_accounting_ticks'] is None


def test_stable_components_keep_ratio_and_guest_fields_are_excluded(tmp_path):
    _, _, report = interval(tmp_path, [100, 10, 20, 100, 8, 0, 0, 5, 40, 30],
                            [110, 12, 25, 105, 8, 1, 0, 6, 900, 800])
    # total is the sum of the first eight fields, never guest/guest_nice.
    assert report['proc_cpu_delta']['total_ticks']['value'] == 24
    assert report['proc_cpu_delta']['steal_ticks']['value'] == 1
    assert report['steal_fraction_of_accounting_ticks'] == 1 / 24


def test_zero_progress_has_no_ratio(tmp_path):
    _, _, report = interval(tmp_path, [10, 0, 0, 20, 0, 0, 0, 0],
                            [10, 0, 0, 20, 0, 0, 0, 0])
    assert report['proc_cpu_delta']['total_ticks']['value'] == 0
    assert report['steal_fraction_of_accounting_ticks'] is None


def test_reboot_resets_cpu_deltas(tmp_path):
    _, _, report = interval(tmp_path, [10, 0, 0, 20, 0, 0, 0, 1],
                            [1, 0, 0, 2, 0, 0, 0, 0], first_boot=123, last_boot=456)
    assert report['proc_cpu_delta']['total_ticks']['state'] == 'epoch_changed'
    assert report['proc_cpu_delta']['steal_ticks']['state'] == 'epoch_changed'
    assert report['steal_fraction_of_accounting_ticks'] is None


def test_missing_component_and_legacy_samples_are_explicitly_uncertain(tmp_path):
    before, after, _ = interval(tmp_path, [10, 0, 0, 20, 3, 0, 0, 1],
                                [20, 0, 0, 25, 3, 0, 0, 2])
    # A sample written before component counters were retained cannot establish
    # monotonicity, even though its aggregate counters remain available.
    before['proc_stat'].pop('_aggregate_components', None)
    report = compare_samples(before, after)
    assert report['proc_cpu_delta']['total_ticks'] == {'state': 'unknown', 'value': None}
    assert report['steal_fraction_of_accounting_ticks'] is None
    assert 'proc_cpu_ids' not in json.dumps(report)


@pytest.mark.parametrize('legacy_side', ['first', 'second', 'both'])
@pytest.mark.parametrize('last, expected_state', [
    ([90, 10, 20, 90, 0, 0, 0, 6], 'reset'),
    ([110, 10, 20, 110, 0, 0, 0, 6], 'unknown'),
    ([100, 10, 20, 99, 0, 0, 0, 6], 'unknown'),
])
def test_legacy_component_history_does_not_hide_aggregate_decrease(
        tmp_path, legacy_side, last, expected_state):
    before, after, _ = interval(
        tmp_path, [100, 10, 20, 100, 0, 0, 0, 5], last)
    if legacy_side in ('first', 'both'):
        before['proc_stat'].pop('_aggregate_components', None)
    if legacy_side in ('second', 'both'):
        after['proc_stat'].pop('_aggregate_components', None)

    report = compare_samples(before, after)
    assert report['proc_cpu_delta']['total_ticks'] == {
        'state': expected_state, 'value': None}
    assert report['proc_cpu_delta']['steal_ticks']['value'] == 1
    assert report['steal_fraction_of_accounting_ticks'] is None
    assert report['levels'][0]['cpu_stat_delta']['usage_usec'] == {
        'state': 'measured', 'value': 0}


@pytest.mark.parametrize('boot_evidence, expected_state', [
    ('changed', 'epoch_changed'),
    ('missing', 'unknown'),
])
def test_legacy_aggregate_reset_obeys_boot_epoch_evidence(
        tmp_path, boot_evidence, expected_state):
    before, after, _ = interval(
        tmp_path, [100, 10, 20, 100, 0, 0, 0, 5],
        [90, 10, 20, 90, 0, 0, 0, 4],
        last_boot=456 if boot_evidence == 'changed' else 123)
    before['proc_stat'].pop('_aggregate_components', None)
    if boot_evidence == 'missing':
        after['proc_stat'].pop('boot_epoch', None)

    report = compare_samples(before, after)
    assert report['proc_cpu_delta']['total_ticks'] == {
        'state': expected_state, 'value': None}
    assert report['proc_cpu_delta']['steal_ticks']['state'] == expected_state
    assert report['steal_fraction_of_accounting_ticks'] is None


def test_truncated_aggregate_sample_is_unknown_and_keeps_cgroup_evidence(tmp_path):
    proc, cg = proc_tree(tmp_path, [100, 10, 20, 100, 0, 0, 0, 5])
    before = sample(proc, cg)
    (proc / 'stat').write_text('cpu 100 10 20\nbtime 123\n')
    after = sample(proc, cg)
    report = compare_samples(before, after)
    assert after['proc_stat'] == {}
    assert report['proc_cpu_delta']['total_ticks'] == {'state': 'unknown', 'value': None}
    assert report['steal_fraction_of_accounting_ticks'] is None
    assert report['capacity']['visible_cpu_quota_ceiling'] == 2
