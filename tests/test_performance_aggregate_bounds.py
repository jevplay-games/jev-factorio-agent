"""Bounds on recorded call aggregates, exercised through the offline reader."""
import gzip
import json
import sys

import pytest

from jev_factorio.performance import PerformanceCounters, cli, summarize


def record(wall, cpu=None):
    metrics = PerformanceCounters().snapshot()
    metrics['calls'] = wall
    if cpu is None:
        del metrics['cpu_calls']
        del metrics['cpu_clock']
    else:
        metrics['cpu_calls'] = cpu
    return {'action': 'observe', 'performance': metrics, 'phases': []}


def call(count, total, maximum, *, cpu=False):
    result = {'count': count, 'total_ns': total, 'max_ns': maximum}
    if not cpu:
        result['failed'] = 0
    return result


def write_record(tmp_path, compressed, row):
    path = tmp_path / ('records.jsonl.gz' if compressed else 'records.jsonl')
    opener = gzip.open if compressed else open
    with opener(path, 'wt', encoding='utf-8') as stream:
        stream.write(json.dumps(row) + '\n')
    return path


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('count,total,maximum', [
    (1, 7, 7), (3, 7, 7), (3, 21, 7), (3, 0, 0),
    (10**400, 10**400, 1),
])
def test_valid_bounds_and_legacy_cpu(tmp_path, compressed, count, total, maximum):
    wall = {'observation': call(count, total, maximum)}
    result = summarize(write_record(tmp_path, compressed, record(wall)))
    assert result['calls']['observation']['total_ns'] == total
    assert result['cpu_timed_records'] == 0
    assert result['cpu_calls'] == {}


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('table', ['wall', 'cpu'])
@pytest.mark.parametrize('count,total,maximum', [(1, 8, 7), (3, 22, 7), (2, 1, 0)])
def test_impossible_aggregate_is_rejected(tmp_path, compressed, table, count, total, maximum):
    wall = {'observation': call(count, total, maximum)}
    cpu = {'observation': call(count, total, maximum, cpu=True)}
    if table == 'cpu':
        wall = {'observation': call(count, 0, 0)}
    else:
        cpu = {}
    path = write_record(tmp_path, compressed, record(wall, cpu))
    with pytest.raises(ValueError, match=r'logical record \(index=1'):
        summarize(path)


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('case', ['missing_wall', 'excess_cpu'])
def test_cpu_counts_require_wall_calls(tmp_path, compressed, case):
    wall = {'observation': call(2, 2, 1)}
    name = 'model_response' if case == 'missing_wall' else 'observation'
    cpu = {name: call(3, 3, 1, cpu=True)}
    with pytest.raises(ValueError, match=r'logical record \(index=1'):
        summarize(write_record(tmp_path, compressed, record(wall, cpu)))


@pytest.mark.parametrize('compressed', [False, True])
def test_partial_cpu_coverage_and_cpu_greater_than_wall_are_valid(tmp_path, compressed):
    wall = {'observation': call(3, 0, 0), 'verification': call(1, 1, 1)}
    cpu = {'observation': call(2, 200, 100, cpu=True)}
    result = summarize(write_record(tmp_path, compressed, record(wall, cpu)))
    assert result['cpu_timed_records'] == 1
    assert result['cpu_calls']['observation']['count'] == 2
    assert result['cpu_calls']['observation']['total_ns'] == 200
    assert 'verification' not in result['cpu_calls']


@pytest.mark.parametrize('compressed', [False, True])
def test_cli_redacts_invalid_aggregate_details(tmp_path, compressed, monkeypatch, capsys):
    row = record({'observation': call(1, 2, 1)}, {})
    row['session_id'] = 'private-session-marker'
    path = write_record(tmp_path, compressed, row)
    monkeypatch.setattr(sys, 'argv', ['performance', str(path)])
    with pytest.raises(SystemExit) as error:
        cli()
    captured = capsys.readouterr()
    assert error.value.code == 2
    assert captured.out == ''
    assert captured.err == 'Could not read a complete, valid performance stream.\n'
    assert 'private-session-marker' not in captured.err


@pytest.mark.parametrize('compressed', [False, True])
def test_cpu_coverage_is_checked_per_record_not_after_summing(tmp_path, compressed):
    first = record({'observation': call(1, 1, 1)},
                   {'observation': call(2, 2, 1, cpu=True)})
    second = record({'observation': call(2, 2, 1)}, {})
    path = tmp_path / ('records.jsonl.gz' if compressed else 'records.jsonl')
    opener = gzip.open if compressed else open
    with opener(path, 'wt', encoding='utf-8') as stream:
        for row in (first, second):
            stream.write(json.dumps(row) + '\n')
    with pytest.raises(ValueError, match=r'logical record \(index=1'):
        summarize(path)


@pytest.mark.parametrize('invalid', ['cpu', 'checkpoint'])
def test_cpu_and_checkpoint_coverage_both_checked(tmp_path, invalid):
    counters = PerformanceCounters()
    counters.call('observation', 1, cpu_ns=1)
    row = {'action': 'observe', 'performance': counters.snapshot(), 'phases': []}
    metrics = row['performance']
    if invalid == 'cpu':
        metrics['cpu_calls']['observation']['count'] = 2
    else:
        metrics['checkpoint_operations']['measured_calls'] = 1
    path = write_record(tmp_path, False, row)
    with pytest.raises(ValueError, match=r'logical record \(index=1'):
        summarize(path)
