"""Persisted stop classification across deterministic monitor polls."""
import json
import sys

from jev_factorio.progress_watch import run_once


def probe(code, session='campaign'):
    sample = {
        'session_id': session,
        'at': 1000,
        'progress_tick': 8,
        'last_progress_at': 1000,
        'checkpoint_status': 'running',
        'owner_phase': 'running',
        'owner_alive': True,
        'child_alive': True,
        'pending': False,
    }
    sample.update(code)
    return [sys.executable, '-c', 'import json; print(json.dumps(' + repr(sample) + '))']


def poll(monkeypatch, command, root):
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr('jev_factorio.progress_watch.time.time', lambda: 1000.0)
    state = run_once(command, None, root, 'campaign')
    assert json.loads((root / 'status.json').read_text(encoding='utf-8')) == state
    return state


def test_run_once_persists_stop_classification_transitions(tmp_path, monkeypatch):
    root = tmp_path / 'monitor-state'
    state = poll(monkeypatch, probe({}), root)
    assert (state['status'], state['reason'], state['attention'],
            state['automatic_recovery_allowed']) == (
                'progressing', 'verified useful progress', False, False)

    missing_child = poll(monkeypatch, probe({'child_alive': False}), root)
    assert (missing_child['status'], missing_child['reason'],
            missing_child['attention'], missing_child['automatic_recovery_allowed']) == (
                'stopped', 'controller process unavailable', True, False)
    repeats = len((root / 'transitions.jsonl').read_text().splitlines())
    poll(monkeypatch, probe({'child_alive': False}), root)
    assert len((root / 'transitions.jsonl').read_text().splitlines()) == repeats

    owner_stop = poll(monkeypatch, probe({'owner_phase': 'stopped_by_service_owner',
                                          'owner_alive': False, 'child_alive': False}), root)
    assert (owner_stop['status'], owner_stop['reason'], owner_stop['attention'],
            owner_stop['automatic_recovery_allowed']) == (
                'stopped', 'stopped by service owner', False, False)

    completed = poll(monkeypatch, probe({'checkpoint_status': 'completed',
                                         'owner_alive': False, 'child_alive': False}), root)
    assert (completed['status'], completed['reason'], completed['attention'],
            completed['automatic_recovery_allowed']) == (
                'completed', 'campaign completed', False, False)
    rows = [json.loads(line) for line in (root / 'transitions.jsonl').read_text().splitlines()]
    assert [row['reason'] for row in rows] == [
        'verified useful progress', 'controller process unavailable',
        'stopped by service owner', 'campaign completed']


def test_stale_or_mismatched_session_stop_remains_unknown(tmp_path, monkeypatch):
    root = tmp_path / 'monitor-state'
    poll(monkeypatch, probe({}), root)
    stale = poll(monkeypatch, probe({'at': 900, 'owner_phase': 'stopped_by_service_owner',
                                     'owner_alive': False, 'child_alive': False}), root)
    assert (stale['status'], stale['reason'], stale['attention'],
            stale['automatic_recovery_allowed']) == (
                'unknown', 'stale or invalid controller heartbeat', True, False)
    mismatched = poll(monkeypatch, probe({'session_id': 'other',
                                          'owner_phase': 'stopped_by_service_owner',
                                          'owner_alive': False, 'child_alive': False}), root)
    assert (mismatched['status'], mismatched['reason'], mismatched['attention'],
            mismatched['automatic_recovery_allowed']) == (
                'unknown', 'probe unavailable', True, False)
