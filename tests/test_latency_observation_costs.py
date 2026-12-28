"""Validate observation cost evidence without adding nested inclusive times."""
import gzip
import json
from copy import deepcopy

import pytest

from jev_factorio.latency_report import analyze
from jev_factorio.observation import ObservationProfile


@pytest.fixture
def profile():
    clock = [0, 0]
    p = ObservationProfile(clock=lambda: clock[0], cpu_clock=lambda: clock[1])

    def advance(wall, cpu):
        clock[0] += wall
        clock[1] += cpu

    def helper():
        advance(8, 3)
        p.rpc('other', lambda: advance(10, 2))
        advance(7, 4)

    p.subcall('entities', helper)
    p.rpc('other', lambda: advance(4, 1))
    advance(5, 1)
    return p.summary()


def capture(tmp_path, profiles, compressed=False):
    path = tmp_path / ('capture.jsonl.gz' if compressed else 'capture.jsonl')
    data = ''.join(json.dumps({'observation_profiles': [p]}) + '\n' for p in profiles)
    if compressed:
        with gzip.open(path, 'wt') as stream:
            stream.write(data)
    else:
        path.write_text(data)
    return analyze(path)


@pytest.mark.parametrize('compressed', [False, True])
def test_nested_costs_reconcile_without_inclusive_double_count(tmp_path, profile, compressed):
    result = capture(tmp_path, [profile], compressed)
    assert result['reconciled_partitions'] == 1
    assert profile['subcalls']['entities']['total_ns'] == 25
    assert result['distributions']['observation_exclusive_wall:helpers']['total_ns'] == 15
    assert result['distributions']['observation_exclusive_wall:rpc']['total_ns'] == 14
    assert result['distributions']['observation_exclusive_cpu:helpers']['total_ns'] == 7
    assert result['distributions']['observation_exclusive_cpu:rpc']['total_ns'] == 3


@pytest.mark.parametrize('group,label,field,value', [
    ('calls', 'other', 'count', 0),
    ('calls', 'other', 'count', True),
    ('subcalls', 'entities', 'failed', 2),
    ('calls', 'other', 'max_ns', -1),
    ('calls', 'other', 'max_ns', True),
    ('calls', 'other', 'max_ns', 15),  # maximum exceeds total
    ('calls', 'other', 'max_ns', 6),   # total exceeds count * maximum
    ('calls', 'other', 'exclusive_ns', 13),  # partition unchanged
    ('calls', 'other', 'exclusive_process_cpu_ns', 2),
    ('subcalls', 'entities', 'exclusive_ns', 14),
    ('subcalls', 'entities', 'exclusive_process_cpu_ns', 6),
    ('calls', 'other', 'exclusive_ns', 15),  # exceeds inclusive total
    ('subcalls', 'entities', 'exclusive_process_cpu_ns', 10),
    ('calls', 'other', 'process_cpu_ns', -1),
    ('calls', 'other', 'exclusive_ns', -1),
])
@pytest.mark.parametrize('compressed', [False, True])
def test_impossible_cost_rejected_at_correct_line(tmp_path, profile, group, label, field, value, compressed):
    bad = deepcopy(profile)
    bad[group][label][field] = value
    with pytest.raises(ValueError, match='Invalid latency record at line 2'):
        capture(tmp_path, [profile, bad], compressed)


def test_zero_duration_and_valid_failed_call(tmp_path):
    p = ObservationProfile(clock=lambda: 0, cpu_clock=lambda: 0)
    def fail():
        raise RuntimeError('failure')
    with pytest.raises(RuntimeError):
        p.rpc('other', fail)
    p.subcall('entities', lambda: None)
    result = capture(tmp_path, [p.summary()])
    assert result['reconciled_partitions'] == 1
    assert result['counts']['observation_calls:other:failed'] == 1
    assert result['distributions']['observation_exclusive_wall:rpc']['total_ns'] == 0


@pytest.mark.parametrize('missing', ['table', 'wall', 'cpu', 'max'])
def test_missing_legacy_detail_remains_unknown(tmp_path, profile, missing):
    if missing == 'table':
        del profile['calls']
    elif missing == 'max':
        del profile['calls']['other']['max_ns']
    else:
        key = 'exclusive_ns' if missing == 'wall' else 'exclusive_process_cpu_ns'
        del profile['calls']['other'][key]
    assert capture(tmp_path, [profile])['reconciled_partitions'] == 1


def test_incomplete_partition_remains_unknown(tmp_path, profile):
    profile['partition_complete'] = False
    for key in ('wall_partition_ns', 'process_cpu_partition_ns', 'unattributed_wall_ns'):
        profile[key] = None
    result = capture(tmp_path, [profile])
    assert result['incomplete_partitions'] == 1
    assert result['reconciled_partitions'] == 0


def test_legacy_profile_without_attribution_accepts_optional_costs(tmp_path, profile):
    del profile['attribution_schema']
    del profile['calls']['other']['exclusive_ns']
    result = capture(tmp_path, [profile])
    assert result['legacy_profiles_without_cpu_partition'] == 1
    assert result['reconciled_partitions'] == 0


def test_merge_preserves_label_distributions_and_call_bounds(tmp_path, profile):
    result = capture(tmp_path, [profile])
    assert result['distributions']['observation_calls:other:exclusive_aggregate']['total_ns'] == 14
    assert result['distributions']['observation_subcalls:entities:process_cpu_aggregate']['total_ns'] == 9
    for field, value in [('count', 0), ('max_ns', 6)]:
        invalid = deepcopy(profile)
        invalid['calls']['other'][field] = value
        with pytest.raises(ValueError, match='Invalid latency record'):
            capture(tmp_path, [invalid])


@pytest.mark.parametrize('group,label,field,value', [
    ('subcalls', 'entities', 'process_cpu_ns', 11),
    ('calls', 'other', 'process_cpu_ns', 22),
    ('subcalls', 'entities', 'total_ns', 30),
    ('calls', 'other', 'total_ns', 59),
    ('calls', 'other', 'max_ns', 30),
])
def test_inclusive_time_excludes_unattributed_time(tmp_path, profile, group, label, field, value):
    entry = profile[group][label]
    if field == 'total_ns':
        del entry['max_ns']
    elif field == 'max_ns':
        entry['total_ns'] = value
    entry[field] = value
    with pytest.raises(ValueError, match='Invalid latency record'):
        capture(tmp_path, [profile])


def test_repeated_inclusive_cpu_can_overlap(tmp_path):
    ticks = iter([0, 0, 0, 10, 10, 11])
    p = ObservationProfile(clock=lambda: 0, cpu_clock=ticks.__next__)
    p.rpc('other', lambda: p.rpc('other', lambda: None))
    result = capture(tmp_path, [p.summary()])
    assert result['distributions']['observation_calls:other:process_cpu_aggregate']['total_ns'] == 20


@pytest.mark.parametrize('cpu', [1, None])
def test_missing_exclusive_cpu_requires_room_in_known_inclusive_cpu(tmp_path, profile, cpu):
    entry = profile['calls']['other']
    del entry['exclusive_process_cpu_ns']
    if cpu is None:
        del entry['process_cpu_ns']
        result = capture(tmp_path, [profile])
        for metric in ('process_cpu_aggregate', 'exclusive_process_cpu_aggregate'):
            assert result['counts'][f'observation_calls:other:{metric}:unavailable'] == 1
    else:
        entry['process_cpu_ns'] = cpu
        with pytest.raises(ValueError, match='Invalid latency record'):
            capture(tmp_path, [profile])


@pytest.mark.parametrize('legacy', [False, True])
def test_inclusive_cpu_bound_requires_complete_attribution(tmp_path, profile, legacy):
    profile['subcalls']['entities']['process_cpu_ns'] = 100
    if legacy:
        del profile['attribution_schema']
    else:
        profile['partition_complete'] = False
        for key in ('wall_partition_ns', 'process_cpu_partition_ns', 'unattributed_wall_ns'):
            profile[key] = None
    capture(tmp_path, [profile])


def test_legacy_partition_fields_do_not_trigger_reconciliation(tmp_path, profile):
    del profile['attribution_schema']
    profile['calls']['other']['exclusive_ns'] -= 1
    result = capture(tmp_path, [profile])
    assert result['legacy_profiles_without_cpu_partition'] == 1
    assert result['distributions']['observation_calls:other:exclusive_aggregate']['total_ns'] == 13


@pytest.mark.parametrize('clock', ['cpu', 'wall'])
@pytest.mark.parametrize('count', [1, 2])
def test_positive_time_requires_a_possible_leaf(tmp_path, clock, count):
    ticks = [0, 0, 5, 10, 10, 10] if count == 1 else [0, 0, 0, 5, 10, 10, 10, 10]
    p = ObservationProfile(iter(ticks).__next__, iter(ticks).__next__)

    def nested_pair():
        p.subcall('entities', lambda: p.rpc('other', lambda: None))

    if count == 1:
        nested_pair()
    else:
        p.rpc('other', nested_pair)
    profile = p.summary()
    rpc = profile['calls']['other']
    field = 'process_cpu_ns' if clock == 'cpu' else 'total_ns'
    assert capture(tmp_path, [profile])['reconciled_partitions'] == 1

    # Every RPC now claims the entire observation, leaving no possible leaf.
    rpc[field] = 10 * count
    if clock == 'wall':
        rpc['max_ns'] = 10
    with pytest.raises(ValueError, match='Invalid latency record'):
        capture(tmp_path, [profile])


def test_zero_time_label_cannot_supply_missing_cpu_leaf(tmp_path, profile):
    profile['calls']['other']['process_cpu_ns'] = 20
    profile['calls']['inventory'] = {
        'count': 1, 'total_ns': 0, 'exclusive_ns': 0,
        'process_cpu_ns': 0, 'exclusive_process_cpu_ns': 0,
    }
    with pytest.raises(ValueError, match='Invalid latency record'):
        capture(tmp_path, [profile])


def test_decode_can_be_the_only_positive_leaf(tmp_path):
    p = ObservationProfile(iter(range(6)).__next__, iter(range(6)).__next__)
    p.rpc('other', lambda: p.decode('{}'))
    assert capture(tmp_path, [p.summary()])['reconciled_partitions'] == 1


@pytest.mark.parametrize('rpc_parent', [False, True])
@pytest.mark.parametrize('field,value', [
    ('process_cpu_ns', 4),  # Only two of the child's three ns.
    ('process_cpu_ns', 2),  # Separate on CPU, nested on wall.
    ('total_ns', 9),
])
def test_parent_must_include_entire_child_on_both_clocks(tmp_path, rpc_parent, field, value):
    wall = iter([0, 0, 6, 10, 10, 10])
    cpu = iter([0, 0, 2, 5, 5, 5])
    p = ObservationProfile(wall.__next__, cpu.__next__)
    if rpc_parent:
        p.rpc('other', lambda: p.subcall('entities', lambda: None))
    else:
        p.subcall('entities', lambda: p.rpc('other', lambda: None))
    profile = p.summary()
    assert capture(tmp_path, [profile])['reconciled_partitions'] == 1
    parent = profile['calls']['other'] if rpc_parent else profile['subcalls']['entities']
    parent[field] = value
    if field == 'total_ns':
        parent['max_ns'] = value
    with pytest.raises(ValueError, match='Invalid latency record at line 1'):
        capture(tmp_path, [profile])


@pytest.mark.parametrize('case', ['single', 'same_name', 'zero_call', 'repeated'])
def test_wall_and_cpu_must_share_a_possible_leaf(tmp_path, case):
    wall = iter([0, 0, 6, 10, 10, 10])
    cpu = iter([0, 0, 2, 5, 5, 5])
    p = ObservationProfile(wall.__next__, cpu.__next__)
    helper = 'other' if case == 'same_name' else 'entities'
    p.subcall(helper, lambda: p.rpc('other', lambda: None))
    profile = p.summary()
    # Keep both partitions intact but make CPU require the opposite nesting.
    profile['subcalls'][helper]['process_cpu_ns'] = 2
    rpc = profile['calls']['other']
    rpc['process_cpu_ns'] = 5
    if case == 'zero_call':
        profile['calls']['inventory'] = {
            'count': 1, 'total_ns': 0, 'exclusive_ns': 0,
            'process_cpu_ns': 0, 'exclusive_process_cpu_ns': 0,
        }
    elif case == 'repeated':
        # Six ns of child CPU cannot fit in just one of the two RPCs.
        rpc.update(count=2, process_cpu_ns=9)
    with pytest.raises(ValueError, match='Invalid latency record at line 1'):
        capture(tmp_path, [profile])


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('repeated', [False, True])
def test_shared_leaf_can_be_zero_on_one_clock(tmp_path, reverse, repeated):
    # Only the RPC advances one clock. Only the helper advances the other.
    first = [0, 0, 0, 4, 4, 4]
    second = [0, 0, 2, 2, 2, 2]
    if repeated:
        first = [0, *first, 4]
        second = [0, *second, 2]
    wall, cpu = (second, first) if reverse else (first, second)
    p = ObservationProfile(iter(wall).__next__, iter(cpu).__next__)

    def nested_pair():
        p.subcall('entities', lambda: p.rpc('other', lambda: None))

    if repeated:
        p.rpc('other', nested_pair)
    else:
        nested_pair()
    assert capture(tmp_path, [p.summary()])['reconciled_partitions'] == 1


@pytest.mark.parametrize('group', ['calls', 'subcalls'])
def test_legacy_label_counters_keep_their_original_range(tmp_path, group):
    large = 10**15 + 1
    entry = {'count': large, 'failed': large, 'total_ns': large, 'max_ns': 1,
             'exclusive_ns': large, 'process_cpu_ns': large, 'exclusive_process_cpu_ns': large}
    legacy = {'schema': 1, 'total_ns': large, group: {'other': entry}}
    result = capture(tmp_path, [legacy])
    prefix = f'observation_{group}:other:'
    assert result['counts'][prefix + 'count'] == large
    assert result['counts'][prefix + 'failed'] == large
    assert result['distributions'][prefix + 'inclusive_aggregate']['total_ns'] == large
    assert result['distributions'][prefix + 'exclusive_process_cpu_aggregate']['total_ns'] == large

    # The next attributed profile must still enforce the label budget.
    current = ObservationProfile(clock=lambda: 0, cpu_clock=lambda: 0)
    current.rpc('other', lambda: None)
    current.subcall('other', lambda: None)
    profile = current.summary()
    profile[group]['other']['count'] = large
    with pytest.raises(ValueError, match='Invalid latency record at line 2'):
        capture(tmp_path, [legacy, profile])
