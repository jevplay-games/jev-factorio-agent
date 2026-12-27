"""Gameplay phase samples must have a start in the same record."""
import gzip
import json
from copy import deepcopy

import pytest

from jev_factorio import telemetry
from jev_factorio.latency_report import analyze


def trace_phases(monkeypatch):
    # Deliberately collide timestamps, including nested calls of the same stage.
    monkeypatch.setattr(telemetry, 'utc_now', lambda: '2026-01-01T00:00:00+00:00')
    ticks = iter([0, 1, 2, 4, 5, 8, 9, 10])
    monkeypatch.setattr(telemetry.time, 'perf_counter', lambda: next(ticks))
    events = []
    with telemetry.phase('dispatch', events.append):
        with pytest.raises(ValueError):
            with telemetry.phase('dispatch', events.append):
                raise ValueError('private exception text')
        with telemetry.phase('planning', events.append):
            pass
    with telemetry.phase('observe', events.append):
        pass
    return events


def write_rows(tmp_path, rows, compressed):
    path = tmp_path / ('capture.jsonl.gz' if compressed else 'capture.jsonl')
    with (gzip.open if compressed else open)(path, 'wt', encoding='utf-8') as stream:
        for row in rows:
            stream.write(json.dumps(row) + '\n')
    return path


@pytest.mark.parametrize('compressed', [False, True])
def test_nested_and_repeated_starts_are_independent(tmp_path, monkeypatch, compressed):
    events = trace_phases(monkeypatch)
    # A start without a terminal remains useful for UTC boundaries.
    unfinished = {**events[-2], 'at_utc': '2026-01-01T00:00:02+00:00'}
    rows = [{'phases': events, 'recorded_at_utc': '2026-01-01T00:00:01+00:00'},
            {'phases': [unfinished], 'recorded_at_utc': '2026-01-01T00:00:03+00:00'},
            {}]  # Legacy records can omit phases entirely.
    report = analyze(write_rows(tmp_path, rows, compressed))
    distributions = report['distributions']
    assert distributions['phase_inclusive:dispatch']['count'] == 2
    assert distributions['phase_inclusive:dispatch']['total_ns'] == 9_000_000_000
    assert distributions['phase_inclusive:planning']['total_ns'] == 1_000_000_000
    assert distributions['phase_inclusive:observe']['count'] == 1
    assert distributions['phase_inclusive:observe']['total_ns'] == 1_000_000_000
    assert distributions['record_utc_to_next_observe_utc_gap']['total_ns'] == 1_000_000_000
    assert distributions['observe_utc_to_record_utc']['count'] == 2


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('damage', ['timestamp', 'duplicate', 'cross_record', 'before_start', 'stage'])
def test_unmatched_terminal_is_sanitized(tmp_path, monkeypatch, compressed, damage):
    events = trace_phases(monkeypatch)
    rows = [{'phases': events}]
    if damage == 'timestamp':
        events[2]['at_utc'] = '2026-01-01T00:00:01+00:00'
    elif damage == 'duplicate':
        events.append(deepcopy(events[2]))
    elif damage == 'cross_record':
        terminal = events.pop()
        rows.append({'phases': [terminal]})
    elif damage == 'before_start':
        events[0], events[5] = events[5], events[0]
    else:
        events[2]['stage'] = 'observe'
    expected_line = 2 if damage == 'cross_record' else 1
    with pytest.raises(ValueError) as exc:
        analyze(write_rows(tmp_path, rows, compressed))
    assert str(exc.value) == f'Invalid latency record at line {expected_line}'
    assert 'private' not in str(exc.value)
