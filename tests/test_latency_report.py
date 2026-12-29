import json
from copy import deepcopy
from pathlib import Path

import pytest

from jev_factorio.latency_report import analyze, distribution
from jev_factorio.observation import ObservationProfile


LEGACY_EXAMPLE = Path(__file__).resolve().parents[1] / 'examples/legacy_latency.fixture.jsonl'


def write(path, rows):
    path.write_text(''.join(json.dumps(row)+'\n' for row in rows))
    return path


def record():
    profile = ObservationProfile()
    profile.subcall('entities', lambda: profile.rpc('other', lambda:'sensitive'))
    return {'session_id':'private-session','process_id':'private-process','code_revision':{'commit':'a'*40},
            'recorded_at_utc':'2026-09-26T00:00:01+00:00',
            'phases':[{'stage':'observe','status':'started','at_utc':'2026-09-26T00:00:00+00:00',
                       'seconds':None,'error_code':None}],
            'observation_profiles':[profile.summary()]}


def test_nearest_rank_and_even_median_are_explicit():
    result=distribution([1,2,3,100])
    assert result['median_ns']==2.5 and result['p95_ns']==100
    assert distribution([])['median_ns'] is None


def test_sanitized_report_reconciles_and_preserves_legacy_unknown(tmp_path):
    row=record()
    row['observation_profiles'].append({'schema':1,'total_ns':50})
    report=analyze(write(tmp_path/'log', [row]))
    assert report['legacy_profiles_without_cpu_partition']==1
    assert report['reconciled_partitions']==1
    assert report['distributions']['observation_process_cpu']['count']==1
    assert not report['native_acceptance_proven']
    assert 'private-' not in json.dumps(report) and 'sensitive' not in json.dumps(report)
    assert report['source_commit']=='a'*40


def test_documented_legacy_report_keeps_missing_clocks_unknown(tmp_path):
    legacy_row = json.loads(LEGACY_EXAMPLE.read_text().splitlines()[0])
    report = analyze(write(tmp_path / 'legacy.jsonl', [legacy_row]))
    d, c = report['distributions'], report['counts']

    assert report['legacy_profiles_without_cpu_partition'] == 1
    assert report['profiles_without_native_profiler_stages'] == 1
    assert report['reconciled_partitions'] == 0
    assert report['iteration_timing']['records_without_prior_timing'] == 1
    assert 'intentional_sleep_separation' in report['unavailable']
    assert 'record_utc_to_next_observe_utc_gap' not in d  # No next observation in this input.
    assert d['observe_utc_to_record_utc'] == distribution([1_000_000_000])
    # A present legacy wall residual is not a CPU or exclusive cost.
    assert {key: value for key, value in d.items() if key.startswith('observation_')} == {
        'observation_wall': distribution([10]),
        'observation_calls:other:inclusive_aggregate': distribution([0]),
        'observation_subcalls:entities:inclusive_aggregate': distribution([6]),
    }
    for label in ('observation_calls:other', 'observation_subcalls:entities'):
        for metric in ('exclusive_aggregate', 'process_cpu_aggregate', 'exclusive_process_cpu_aggregate'):
            assert c[f'{label}:{metric}:unavailable'] == 1


def test_documented_report_reconciles_only_exclusive_attributed_costs():
    report = analyze(LEGACY_EXAMPLE)
    d = report['distributions']

    assert report['records'] == 2
    assert report['observation_profiles'] == 2
    assert report['legacy_profiles_without_cpu_partition'] == 1
    assert report['reconciled_partitions'] == 1
    assert d['observation_wall'] == distribution([10, 100])
    assert d['observation_process_cpu'] == distribution([70])
    for clock, expected in [('wall', [20, 30, 0, 50]), ('cpu', [10, 20, 0, 40])]:
        prefix = f'observation_exclusive_{clock}:'
        parts = [d[prefix + name] for name in ('rpc', 'helpers', 'decode', 'unattributed')]
        assert parts == [distribution([value]) for value in expected]
        assert sum(part['total_ns'] for part in parts) == {'wall': 100, 'cpu': 70}[clock]
    helper = 'observation_subcalls:entities:'
    assert d[helper + 'inclusive_aggregate'] == distribution([6, 50])
    assert d[helper + 'exclusive_aggregate'] == distribution([30])
    assert d['observation_calls:other:inclusive_aggregate'] == distribution([0, 20])
    assert 'not additive' in report['scopes']['observation_labels']
    assert report['native_acceptance_proven'] is False


def test_native_profiler_stages_are_nested_and_missing_is_not_zero(tmp_path):
    first=record()
    first['observation_profiles'][0]['native_ns']={
        'campaign_snapshot':2_000_000, 'discovery':0}
    first['observation_profiles'][0]['native_timing_available']=True
    second=deepcopy(first)
    second['observation_profiles'][0]['native_ns']={}
    second['observation_profiles'][0]['native_timing_available']=False
    third=deepcopy(first)
    third['observation_profiles'][0].pop('native_ns')
    third['observation_profiles'][0].pop('native_timing_available')
    for row in (first,second,third):
        row['phases']=[]
    result=analyze(write(tmp_path/'log',[first,second,third]))
    assert result['profiles_with_native_profiler_stages']==1
    assert result['profiles_without_native_profiler_stages']==2
    assert result['distributions']['observation_native_stage:campaign_snapshot:nested']=={
        'count':1,'median_ns':2_000_000,'p95_ns':2_000_000,'total_ns':2_000_000}
    assert result['distributions']['observation_native_stage:discovery:nested']['median_ns']==0
    assert 'observation_native_stage:serialize:nested' not in result['distributions']
    assert result['counts']['observation_native_stage:discovery:unavailable']==2
    assert result['counts']['observation_native_stage:serialize:unavailable']==3
    assert 'not_additive' in result['scopes']['observation_native_stage']


@pytest.mark.parametrize('native,available', [
    ({'private-lua':1},True), ({'discovery':-1},True),
    ({'discovery':True},True), ({'discovery':10**15+1},True),
    ({'discovery':1},False), ([],False),
])
def test_native_profiler_malformed_or_disputed_evidence_fails_closed(tmp_path,native,available):
    row=record()
    row['observation_profiles'][0]['native_ns']=native
    row['observation_profiles'][0]['native_timing_available']=available
    with pytest.raises(ValueError,match='Invalid latency record'):
        analyze(write(tmp_path/'log',[row]))


def test_gap_is_record_to_next_observation_not_watchdog_delay():
    result = analyze(LEGACY_EXAMPLE)
    d = result['distributions']
    assert d['record_utc_to_next_observe_utc_gap'] == distribution([2_000_000_000])
    assert 'UTC' in result['scopes']['gap']
    assert 'intentional_sleep_separation' in result['unavailable']
    assert not any(key.startswith('iteration_gap:') for key in d)


@pytest.mark.parametrize('damage', ['partition','negative','label','mixed','truncated','budget','nan'])
def test_bad_captures_fail_closed(tmp_path,damage):
    first=record();second=deepcopy(first)
    first['phases']=[];second['phases']=[]
    if damage=='partition': first['observation_profiles'][0]['wall_partition_ns']['rpc']+=1
    if damage=='negative': first['observation_profiles'][0]['process_cpu_ns']=-1
    if damage=='label': first['observation_profiles'][0]['calls']['private-url']={}
    if damage=='mixed': second['code_revision']['commit']='b'*40
    if damage=='nan': first['observation_profiles'][0]['total_ns']=float('nan')
    path=write(tmp_path/'log',[first,second])
    if damage=='truncated': path.write_text(path.read_text().rstrip())
    with pytest.raises(ValueError): analyze(path,max_records=1 if damage=='budget' else 100)


def test_label_aggregates_nested_repeated_failed_and_legacy(tmp_path):
    row = record()
    p = row['observation_profiles'][0]
    # Two helper calls aggregated into one observation, one containing two RPCs.
    p.update(total_ns=100, process_cpu_ns=70, unattributed_wall_ns=50,
             wall_partition_ns={'rpc': 20, 'helpers': 30, 'decode': 0, 'unattributed': 50},
             process_cpu_partition_ns={'rpc': 10, 'helpers': 20, 'decode': 0, 'unattributed': 40})
    p['calls'] = {'other': {'count': 2, 'failed': 1, 'total_ns': 20, 'max_ns': 15,
                            'exclusive_ns': 20, 'process_cpu_ns': 10, 'exclusive_process_cpu_ns': 10}}
    p['subcalls'] = {'entities': {'count': 2, 'failed': 1, 'total_ns': 50, 'max_ns': 40,
                                  'exclusive_ns': 30, 'process_cpu_ns': 30, 'exclusive_process_cpu_ns': 20}}
    legacy = {'schema': 1, 'total_ns': 10, 'calls': {'other': {'count': 1, 'total_ns': 0}}}
    partial = deepcopy(p)
    del partial['calls']['other']['exclusive_ns']
    del partial['subcalls']['entities']['process_cpu_ns']
    row['observation_profiles'] = [p, legacy, partial]
    result = analyze(write(tmp_path/'log', [row]))
    d, c = result['distributions'], result['counts']
    assert d['observation_subcalls:entities:exclusive_aggregate']['total_ns'] == 60
    assert d['observation_subcalls:entities:process_cpu_aggregate']['count'] == 1
    assert d['observation_calls:other:inclusive_aggregate']['count'] == 3
    assert d['observation_calls:other:exclusive_aggregate']['count'] == 1
    assert c['observation_calls:other:count'] == 5
    assert c['observation_calls:other:failed'] == 2
    assert c['observation_calls:other:exclusive_aggregate:unavailable'] == 2
    assert c['observation_subcalls:process_cpu_aggregate:incomplete_profiles'] == 1
    assert 'overlap' in result['scopes']['observation_labels']
    assert 'helper_retry_and_backoff' in result['unavailable']
    assert 'opaque_helper_transport_decomposition' in result['unavailable']
    assert 'private-' not in json.dumps(result) and 'sensitive' not in json.dumps(result)


@pytest.mark.parametrize('group,label', [('calls', 'other'), ('subcalls', 'entities')])
@pytest.mark.parametrize('missing', ['table', 'label'])
@pytest.mark.parametrize('reverse', [False, True])
def test_absent_label_and_table_count_as_unavailable(tmp_path, group, label, missing, reverse):
    row = record()
    present = {'schema': 1, 'total_ns': 10, group: {label: {
        'count': 1, 'total_ns': 0, 'exclusive_ns': 0,
        'process_cpu_ns': 0, 'exclusive_process_cpu_ns': 0}}}
    absent = {'schema': 1, 'total_ns': 10}
    if missing == 'label':
        absent[group] = {}
    row['observation_profiles'] = [present, absent][:: -1 if reverse else 1]
    result = analyze(write(tmp_path/'log', [row]))
    for metric in ('inclusive_aggregate', 'exclusive_aggregate',
                   'process_cpu_aggregate', 'exclusive_process_cpu_aggregate'):
        key = f'observation_{group}:{label}:{metric}'
        assert result['distributions'][key] == distribution([0])
        assert result['counts'][key + ':unavailable'] == 1


@pytest.mark.parametrize('field,value', [
    ('exclusive_ns', -1), ('exclusive_ns', True), ('exclusive_ns', 10**15+1),
    ('exclusive_ns', 21), ('process_cpu_ns', '1'), ('exclusive_process_cpu_ns', 11),
    ('count', 10**15+1), ('total_ns', 10**15+1), ('failed', 3),
])
def test_bad_label_counters_rejected(tmp_path, field, value):
    row = record()
    entry = row['observation_profiles'][0]['calls']['other']
    entry.update(count=2, failed=0, total_ns=20, exclusive_ns=20,
                 process_cpu_ns=10, exclusive_process_cpu_ns=10)
    entry[field] = value
    with pytest.raises(ValueError, match='Invalid latency record'):
        analyze(write(tmp_path/'log', [row]))


@pytest.mark.parametrize('group,field', [('calls','exclusive_ns'),
                                         ('subcalls','exclusive_ns'),
                                         ('calls','exclusive_process_cpu_ns'),
                                         ('subcalls','exclusive_process_cpu_ns')])
def test_complete_label_sets_must_match_partitions(tmp_path, group, field):
    row = record()
    entry = next(iter(row['observation_profiles'][0][group].values()))
    entry[field] = max(0, entry[field] - 1)
    # Guarantee a mismatch even when the clock sampled zero.
    part = 'wall_partition_ns' if field == 'exclusive_ns' else 'process_cpu_partition_ns'
    category = 'rpc' if group == 'calls' else 'helpers'
    if entry[field] == row['observation_profiles'][0][part][category]:
        entry[field] += 1
    with pytest.raises(ValueError, match='Invalid latency record'):
        analyze(write(tmp_path/'log', [row]))


@pytest.mark.parametrize('group,field', [('calls', 'exclusive_ns'),
                                         ('subcalls', 'exclusive_ns'),
                                         ('calls', 'exclusive_process_cpu_ns'),
                                         ('subcalls', 'exclusive_process_cpu_ns')])
@pytest.mark.parametrize('subtotal', [14, 15, 19, 20, 21])
def test_partial_label_subtotals_must_allow_partition_reconciliation(tmp_path, group, field, subtotal):
    row = record()
    profile = row['observation_profiles'][0]
    category = 'rpc' if group == 'calls' else 'helpers'
    parts = {'rpc': 0, 'helpers': 0, 'decode': 0, 'unattributed': 80}
    parts[category] = 20
    profile.update(total_ns=100, process_cpu_ns=100, unattributed_wall_ns=80,
                   wall_partition_ns=parts.copy(), process_cpu_partition_ns=parts.copy(),
                   calls={}, subcalls={})
    profile[group] = {
        'other': {'count': 2, 'total_ns': 25, 'process_cpu_ns': 25, field: subtotal},
        'inventory': {'count': 1, 'total_ns': 5, 'process_cpu_ns': 5},
    }
    path = write(tmp_path/'log', [row])
    if subtotal > 20 or subtotal + 5 < 20:
        with pytest.raises(ValueError, match='Invalid latency record'):
            analyze(path)
    else:
        result = analyze(path)
        metric = 'exclusive_aggregate' if field == 'exclusive_ns' else 'exclusive_process_cpu_aggregate'
        assert result['distributions'][f'observation_{group}:other:{metric}']['total_ns'] == subtotal
        assert result['counts'][f'observation_{group}:{metric}:incomplete_profiles'] == 1


def test_profiled_nested_calls_and_failures_reach_report(tmp_path):
    wall = iter(range(0, 1000, 10))
    cpu = iter(range(0, 1000, 3))
    profile = ObservationProfile(lambda: next(wall), lambda: next(cpu))

    def failed():
        raise RuntimeError('private-command')

    def helper():
        profile.rpc('other', lambda: 'private-response')
        try:
            profile.rpc('other', failed)
        except RuntimeError:
            pass
    profile.subcall('entities', helper)
    profile.subcall('entities', lambda: None)
    row = record()
    row['observation_profiles'] = [profile.summary()]
    result = analyze(write(tmp_path/'log', [row]))
    assert result['counts']['observation_calls:other:count'] == 2
    assert result['counts']['observation_calls:other:failed'] == 1
    assert result['counts']['observation_subcalls:entities:count'] == 2
    assert result['distributions']['observation_calls:other:exclusive_aggregate']['count'] == 1
    assert 'private-' not in json.dumps(result)


@pytest.mark.parametrize('group,method', [('calls', 'rpc'), ('subcalls', 'subcall')])
@pytest.mark.parametrize('clock', ['wall', 'cpu'])
def test_incomplete_label_timings_excluded_but_zero_and_legacy_kept(tmp_path, group, method, clock):
    ordered = [0, 10, 14, 15]
    regressed = [0, 10, 5, 15]
    zero = [0, 10, 10, 15]

    def measured(wall, cpu):
        profile = ObservationProfile(iter(wall).__next__, iter(cpu).__next__)
        getattr(profile, method)('other', lambda: None)
        return profile.summary()

    bad = measured(regressed, ordered) if clock == 'wall' else measured(ordered, regressed)
    assert bad['partition_complete'] is False
    legacy = measured(ordered, ordered)
    del legacy['attribution_schema']
    del legacy['partition_complete']
    row = {'observation_profiles': [bad, measured(zero, zero), legacy]}
    result = analyze(write(tmp_path/'log', [row]))
    counts = result['counts']
    assert counts[f'observation_{group}:other:count'] == 3
    for metric in ('inclusive_aggregate', 'exclusive_aggregate',
                   'process_cpu_aggregate', 'exclusive_process_cpu_aggregate'):
        label = f'observation_{group}:other:{metric}'
        assert result['distributions'][label] == distribution([0, 4])
        assert counts[label + ':unavailable'] == 1
        assert counts[f'observation_{group}:{metric}:complete_profiles'] == 2
        assert counts[f'observation_{group}:{metric}:incomplete_profiles'] == 1
