"""Campaign timing samples must not silently disappear on malformed input."""

import pytest

from jev_factorio.campaign_report import analyze
from test_campaign_report import records, write


@pytest.mark.parametrize('value', [None, True, False, -1, '1', float('nan'), float('inf'), 10**400])
@pytest.mark.parametrize('stage', ['observe', 'pre_dispatch_observe', 'post_dispatch_observe', 'dispatch'])
def test_returned_phase_rejects_invalid_seconds_in_interior_row(tmp_path, stage, value):
    rows = records()
    rows[1]['phases'] = [{'stage': stage, 'status': 'returned', 'seconds': value}]
    with pytest.raises(ValueError):
        analyze(write(tmp_path/'capture.jsonl', rows))


@pytest.mark.parametrize('phases', [None, {}, 'bad', [None], [[]], [{'stage': [], 'status': 'returned'}],
                                    [{'stage': 'observe', 'status': []}],
                                    [{'stage': 'observe', 'status': 'returned'}]])
def test_malformed_phase_structure_is_rejected(tmp_path, phases):
    rows = records()
    rows[1]['phases'] = phases
    with pytest.raises(ValueError):
        analyze(write(tmp_path/'capture.jsonl', rows))


@pytest.mark.parametrize('profiles', [None, {}, 'bad', [None], [[]], [{}], [{'schema': True}],
                                      [{'schema': 1.0}], [{'schema': 2}]])
def test_malformed_profile_structure_or_schema_is_rejected(tmp_path, profiles):
    rows = records()
    rows[1]['observation_profiles'] = profiles
    with pytest.raises(ValueError):
        analyze(write(tmp_path/'capture.jsonl', rows))


@pytest.mark.parametrize('group', ['calls', 'subcalls', 'native_ns'])
@pytest.mark.parametrize('bad_map', [None, [], 'bad', {'': 0}])
def test_malformed_timing_map_is_rejected(tmp_path, group, bad_map):
    rows = records()
    rows[1]['observation_profiles'] = [{'schema': 1, group: bad_map}]
    with pytest.raises(ValueError):
        analyze(write(tmp_path/'capture.jsonl', rows))


@pytest.mark.parametrize('group', ['calls', 'subcalls'])
@pytest.mark.parametrize('entry', [None, [], 'bad', {}, {'total_ns': None}, {'total_ns': True},
                                   {'total_ns': -1}, {'total_ns': 1.5}, {'total_ns': 10**400}])
def test_malformed_call_entry_is_rejected(tmp_path, group, entry):
    rows = records()
    rows[1]['observation_profiles'] = [{'schema': 1, group: {'sample': entry}}]
    with pytest.raises(ValueError):
        analyze(write(tmp_path/'capture.jsonl', rows))


@pytest.mark.parametrize('value', [None, True, -1, 1.5, '1', 10**400])
def test_malformed_native_duration_is_rejected(tmp_path, value):
    rows = records()
    rows[1]['observation_profiles'] = [{'schema': 1, 'native_ns': {'sample': value}}]
    with pytest.raises(ValueError):
        analyze(write(tmp_path/'capture.jsonl', rows))


def test_valid_zero_distinct_nested_series_and_failed_phases(tmp_path):
    rows = records()
    rows[0].pop('phases')  # legacy without optional timing
    rows[1]['phases'] = [
        {'stage': 'observe', 'status': 'returned', 'seconds': 0},
        {'stage': 'observe', 'status': 'failed', 'seconds': 1000},
        {'stage': 'dispatch', 'status': 'started', 'seconds': None},
        {'stage': 'dispatch', 'status': 'returned', 'seconds': 4},
    ]
    rows[2]['phases'] = [{'stage': 'observe', 'status': 'returned', 'seconds': 2},
                         {'stage': 'observe', 'status': 'returned', 'seconds': 2}]
    rows[1]['observation_profiles'] = [
        {'schema': 1, 'calls': {'same': {'total_ns': i * 10**9}},
         'subcalls': {'same': {'total_ns': (i + 1) * 10**9}},
         'native_ns': {'same': (i + 2) * 10**9}}
        for i in [*range(10), 9, *range(10, 19)]
    ]
    result = analyze(write(tmp_path/'capture.jsonl', rows))
    assert result['measurement_eligible']
    timing = result['timing_seconds']
    assert timing['phase:observe'] == {'count': 3, 'p50': 2, 'p95': 2, 'sum': 4}
    assert timing['phase:dispatch'] == {'count': 1, 'p50': 4, 'p95': 4, 'sum': 4}
    assert timing['calls:same'] == {'count': 20, 'p50': 9, 'p95': 17, 'sum': 180}
    assert timing['subcalls:same'] == {'count': 20, 'p50': 10, 'p95': 18, 'sum': 200}
    assert timing['native:same'] == {'count': 20, 'p50': 11, 'p95': 19, 'sum': 220}


def test_large_integer_phases_keep_exact_values_and_cli_serializes(tmp_path, capsys):
    import json
    from jev_factorio.campaign_report import main

    rows = records()
    for row in rows:
        row['phases'] = []
    rows[1]['phases'] = [
        {'stage': 'observe', 'status': 'returned', 'seconds': value}
        for value in (10**308, 10**308, 2**53 + 1)
    ]
    path = write(tmp_path/'large.jsonl', rows)
    main([str(path)])
    timing = json.loads(capsys.readouterr().out)['timing_seconds']['phase:observe']
    assert timing == {'count': 3, 'p50': 10**308, 'p95': 10**308,
                      'sum': 2 * 10**308 + 2**53 + 1}
    assert analyze(path)['timing_seconds']['phase:observe']['sum'] == timing['sum']


@pytest.mark.parametrize('values', [[1e308, 1e308], [10**308, 10**308, 1.0]])
def test_overflowing_phase_totals_are_rejected_during_analysis_and_cli(tmp_path, capsys, values):
    from jev_factorio.campaign_report import main

    rows = records()
    for row in rows:
        row['phases'] = []
    rows[1]['phases'] = [
        {'stage': 'observe', 'status': 'returned', 'seconds': value}
        for value in values
    ]
    path = write(tmp_path/'overflow.jsonl', rows)
    with pytest.raises(ValueError, match='timing'):
        analyze(path)
    with pytest.raises(SystemExit) as error:
        main([str(path)])
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert 'Invalid campaign evidence: ValueError' in captured.err


def test_overflowing_profile_total_is_rejected(tmp_path):
    rows = records()
    rows[1]['observation_profiles'] = [
        {'schema': 1, 'native_ns': {'sample': 10**317}},
        {'schema': 1, 'native_ns': {'sample': 10**317}},
    ]
    with pytest.raises(ValueError, match='timing'):
        analyze(write(tmp_path/'profiles.jsonl', rows))
