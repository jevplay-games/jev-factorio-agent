"""Gameplay phase samples must have a start in the same record."""
import gzip
import json
from contextlib import ExitStack
from copy import deepcopy

import pytest

from jev_factorio import telemetry
from jev_factorio.latency_report import analyze

from attempt_helpers import ReceiptBackend, controller, install_plan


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


def test_controller_keeps_dispatch_pair_across_phase_limit(tmp_path, monkeypatch):
    class BusyBackend(ReceiptBackend):
        def execute_traced(self, action, parameters, trace):
            for _ in range(self.lookups):
                with telemetry.phase('entity_lookup', trace):
                    pass
            return self.execute(action, parameters)

    backend = BusyBackend()
    backend.lookups = 32
    install_plan(monkeypatch, backend)
    loop = controller(tmp_path, backend)
    assert loop.step()['verified']
    report = analyze(loop.log_file)
    row = json.loads(loop.log_file.read_text())
    assert row['phases_truncated'] is True
    assert len(row['phases']) == 64
    assert report['counts']['phase:truncated_records'] == 1
    assert report['distributions']['phase_inclusive:dispatch']['count'] == 1
    assert sum(d['count'] for name, d in report['distributions'].items()
               if name.startswith('phase_inclusive:')) == 32
    assert row['attempt_outcomes'][0]['dispatch_phases']['dispatch']['status'] == 'returned'

    backend.lookups = 0
    assert loop.step()['phases_truncated'] is False
    assert analyze(loop.log_file)['counts']['phase:truncated_records'] == 1


def test_deep_nesting_with_repeated_timestamps_stays_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, 'utc_now', lambda: '2026-01-01T00:00:00+00:00')
    loop = controller(tmp_path, ReceiptBackend())
    with telemetry.phase('dispatch', loop._diagnostic_trace):
        with ExitStack() as nested:
            for _ in range(63):
                nested.enter_context(telemetry.phase('entity_lookup', loop._diagnostic_trace))
            assert len(loop._phases) == 64
            assert loop._phases_truncated is False
            nested.enter_context(telemetry.phase('entity_lookup', loop._diagnostic_trace))
            assert len(loop._phases) == 64
            assert loop._phases_truncated is True
    row = {'phases': loop._phases, 'phases_truncated': loop._phases_truncated}
    report = analyze(write_rows(tmp_path, [row], False))
    assert 'phase_inclusive:dispatch' not in report['distributions']
    assert report['distributions']['phase_inclusive:entity_lookup']['count'] == 32


def legacy_tail():
    events = []
    with telemetry.phase('dispatch', events.append):
        for _ in range(32):
            with telemetry.phase('entity_lookup', events.append):
                pass
    return events[-64:]


@pytest.mark.parametrize('compressed', [False, True])
def test_capped_legacy_tail_counts_only_matched_durations(tmp_path, compressed):
    events = legacy_tail()
    report = analyze(write_rows(tmp_path, [{'phases': events}], compressed))
    assert report['counts']['phase:legacy_unmatched_completions'] == 2
    assert 'phase_inclusive:dispatch' not in report['distributions']
    assert report['distributions']['phase_inclusive:entity_lookup']['count'] == 31


@pytest.mark.parametrize('marker', [True, False])
def test_marked_records_never_use_legacy_exception(tmp_path, marker):
    row = {'phases': legacy_tail(), 'phases_truncated': marker}
    with pytest.raises(ValueError, match='^Invalid latency record at line 1$'):
        analyze(write_rows(tmp_path, [row], False))


@pytest.mark.parametrize('size', [63, 65])
def test_only_exact_legacy_cap_allows_missing_starts(tmp_path, size):
    events = legacy_tail()
    row = {'phases': (events + [events[-1]])[:size]}
    with pytest.raises(ValueError, match='^Invalid latency record at line 1$'):
        analyze(write_rows(tmp_path, [row], False))


def test_legacy_tail_still_validates_unmatched_events(tmp_path):
    events = legacy_tail()
    events[-1]['seconds'] = -1
    with pytest.raises(ValueError, match='^Invalid latency record at line 1$'):
        analyze(write_rows(tmp_path, [{'phases': events}], False))


@pytest.mark.parametrize('marker', [0, None, 'true'])
def test_truncation_marker_must_be_boolean(tmp_path, marker):
    row = {'phases': [], 'phases_truncated': marker}
    with pytest.raises(ValueError, match='^Invalid latency record at line 1$'):
        analyze(write_rows(tmp_path, [row], False))


def test_marked_records_enforce_controller_event_budget(tmp_path):
    start = legacy_tail()[1]
    row = {'phases': [start] * 65, 'phases_truncated': True}
    with pytest.raises(ValueError, match='^Invalid latency record at line 1$'):
        analyze(write_rows(tmp_path, [row], False))
