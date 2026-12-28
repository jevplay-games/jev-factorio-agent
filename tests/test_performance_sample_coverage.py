"""Per-record relationships in producer timing and checkpoint snapshots."""
import json
from copy import deepcopy

import pytest

from jev_factorio.performance import PerformanceCounters, summarize


COVERAGE = ('measured_calls', 'io_measured_calls', 'phase_fields_present_calls')


def record(counters, tick):
    return {'session_id': 'coverage-session', 'tick': tick, 'action': 'observe',
            'phases': [], 'performance': counters.snapshot()}


def write_rows(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


def full_checkpoint(status):
    return {'status': status, 'bytes': 1000, 'capture_ns': 0, 'json_encode_ns': 0,
            'capture_calls': 0, 'serialization_calls': 0, 'file_sync_calls': 0,
            'directory_sync_calls': 0, 'parent_directory_sync_calls': 0,
            'verification_read_calls': 0, 'verification_read_bytes': 0}


def test_producer_snapshots_allow_partial_cpu_and_overlapping_checkpoint_coverage(tmp_path):
    counters = PerformanceCounters()
    counters.call('observation', 0, cpu_ns=30)
    counters.call('observation', 10, failed=True)
    counters.call('verification', 0, cpu_ns=0)
    for status in ('written', 'unchanged', 'failed', 'disabled'):
        counters.checkpoint(full_checkpoint(status))
    current = record(counters, 10)
    legacy = deepcopy(current)
    for field in ('cpu_clock', 'cpu_calls', 'checkpoint_operations'):
        del legacy['performance'][field]
    empty = record(PerformanceCounters(), 12)
    path = tmp_path / 'samples.jsonl'
    write_rows(path, [current, legacy, empty, {'action': 'observe'}])
    result = summarize(path)
    assert result['instrumented_records'] == 3
    assert result['legacy_records'] == 1
    assert result['cpu_timed_records'] == 2
    assert result['cpu_calls']['observation']['count'] == 1
    assert result['cpu_calls']['observation']['total_ns'] == 30
    assert result['calls']['observation']['count'] == 4
    assert all(result['checkpoint_operations'][key] == 4 for key in COVERAGE)
    assert result['checkpoints']['failed'] == result['checkpoints']['unchanged'] == 2


@pytest.mark.parametrize('kind', ['orphan', 'excess_cpu', *COVERAGE])
def test_contradictions_are_rejected_per_record_despite_adjacent_surplus(tmp_path, kind):
    good = PerformanceCounters()
    for _ in range(4):
        good.call('observation', 0)
        good.checkpoint(full_checkpoint('unchanged'))
    bad = PerformanceCounters()
    bad.call('observation', 0, cpu_ns=0)
    bad.checkpoint(full_checkpoint('written'))
    first, second = record(good, 20), record(bad, 21)
    metrics = second['performance']
    if kind == 'orphan':
        metrics['cpu_calls']['verification'] = metrics['cpu_calls'].pop('observation')
        good.call('verification', 0)
        first = record(good, 20)
    elif kind == 'excess_cpu':
        metrics['cpu_calls']['observation']['count'] = 2
    else:
        metrics['checkpoint_operations'][kind] = 2
    path = tmp_path / 'contradiction.jsonl'
    write_rows(path, [first, second])
    with pytest.raises(ValueError, match=r'logical record \(index=2, session_id=coverage-session, tick=21, action=observe\)'):
        summarize(path)


@pytest.mark.parametrize('kind', COVERAGE)
def test_bytes_written_cannot_inflate_checkpoint_coverage(tmp_path, kind):
    counters = PerformanceCounters()
    counters.checkpoint(full_checkpoint('written'))
    row = record(counters, 30)
    row['performance']['checkpoint_operations'][kind] = 2
    path = tmp_path / 'bytes.jsonl'
    write_rows(path, [row])
    with pytest.raises(ValueError, match='tick=30'):
        summarize(path)


@pytest.mark.parametrize('corruption, error', [
    ('call_total', 'Invalid nonnegative performance counter'),
    ('checkpoint_coverage', 'Checkpoint coverage exceeds checkpoint count'),
])
def test_call_bounds_and_checkpoint_coverage_are_both_enforced(tmp_path, corruption, error):
    counters = PerformanceCounters()
    counters.call('observation', 10, cpu_ns=5)
    counters.checkpoint(full_checkpoint('written'))
    row = record(counters, 40)
    metrics = row['performance']
    if corruption == 'call_total':
        metrics['calls']['observation'].update(count=2, total_ns=30, max_ns=10)
    else:
        metrics['checkpoint_operations']['measured_calls'] = 2
    path = tmp_path / 'combined-validation.jsonl'
    write_rows(path, [row])
    with pytest.raises(ValueError, match='tick=40') as exc:
        summarize(path)
    assert str(exc.value.__cause__) == error
