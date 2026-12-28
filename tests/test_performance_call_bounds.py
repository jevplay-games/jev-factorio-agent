"""Validate per-record wall and CPU call aggregates in offline reports."""
import gzip
import json

import pytest

from jev_factorio.performance import PerformanceCounters, summarize


def record():
    counters = PerformanceCounters()
    counters.call('observation', 10, failed=True, cpu_ns=30)
    counters.call('observation', 0)
    return {'performance': counters.snapshot(), 'phases': [], 'action': 'observe'}


def write_stream(path, rows, compressed):
    opener = gzip.open if compressed else open
    with opener(path, 'wt', encoding='utf-8') as stream:
        for row in rows:
            stream.write(json.dumps(row) + '\n')


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('corruption', ['wall_total', 'cpu_total', 'orphan', 'cpu_count'])
def test_inconsistent_second_record_is_rejected(tmp_path, compressed, corruption):
    first, second = record(), record()
    second.update(session_id='session-test', tick=42)
    metrics = second['performance']
    if corruption == 'wall_total':
        metrics['calls']['observation'].update(count=2, total_ns=100, max_ns=20)
    elif corruption == 'cpu_total':
        metrics['cpu_calls']['observation'].update(count=2, total_ns=100, max_ns=20)
    elif corruption == 'orphan':
        metrics['cpu_calls']['model_response'] = {'count': 1, 'total_ns': 0, 'max_ns': 0}
    else:
        metrics['cpu_calls']['observation'].update(count=3, total_ns=30, max_ns=30)
    path = tmp_path / ('report.jsonl.gz' if compressed else 'report.jsonl')
    write_stream(path, [first, second], compressed)
    with pytest.raises(ValueError, match=r'logical record \(index=2, session_id=session-test, tick=42, action=observe\)'):
        summarize(path)


@pytest.mark.parametrize('compressed', [False, True])
def test_real_counters_partial_cpu_zero_and_historical_records(tmp_path, compressed):
    current = record()
    counters = PerformanceCounters()
    counters.call('verification', 0, cpu_ns=0)
    zero = {'performance': counters.snapshot(), 'phases': []}
    historical = record()
    del historical['performance']['cpu_calls']
    del historical['performance']['cpu_clock']
    path = tmp_path / ('valid.jsonl.gz' if compressed else 'valid.jsonl')
    write_stream(path, [current, zero, historical], compressed)
    result = summarize(path)
    assert result['instrumented_records'] == 3
    assert result['cpu_timed_records'] == 2
    assert result['calls']['observation']['total_ns'] == 20
    assert result['cpu_calls']['observation']['total_ns'] == 30
    assert result['cpu_calls']['verification']['total_ns'] == 0


def test_large_representable_aggregates_and_boundary(tmp_path):
    row = record()
    huge = 10 ** 1000
    row['performance']['calls']['observation'].update(count=huge, total_ns=huge * 2, max_ns=2)
    row['performance']['cpu_calls']['observation'].update(count=huge, total_ns=huge * 3, max_ns=3)
    path = tmp_path / 'large.jsonl'
    write_stream(path, [row], False)
    result = summarize(path)
    assert result['calls']['observation']['mean_ns'] == 2
    assert result['cpu_calls']['observation']['mean_ns'] == 3
