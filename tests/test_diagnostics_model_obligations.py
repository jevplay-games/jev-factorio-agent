"""Offline CLI reports saved model obligations without exposing their contents."""
import json
import subprocess
import sys

import pytest

from jev_factorio.memory import CampaignMemory
from test_two_stage_controller import campaign


def diagnostic(path, session, *extra):
    return subprocess.run(
        [sys.executable, '-m', 'jev_factorio.diagnostics', str(path),
         '--session-id', session, '--target', 'bootstrap_mining', *extra],
        capture_output=True, text=True, timeout=20)


@pytest.mark.parametrize('phase', [
    'assessment_ready', 'assessment_pending', 'assessment_received',
    'choice_ready', 'choice_pending', 'choice_received', 'settled',
])
def test_controller_checkpoint_phases_are_bounded_and_read_only(tmp_path, monkeypatch, phase):
    loop, backend, path = campaign(tmp_path, monkeypatch)
    save = loop._save

    class PowerLoss(BaseException):
        pass

    def crash():
        save()
        if loop.memory.two_stage_decision and loop.memory.two_stage_decision['phase'] == phase:
            raise PowerLoss()

    monkeypatch.setattr(loop, '_save', crash)
    with pytest.raises(PowerLoss):
        loop.step()
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    result = diagnostic(path, backend.session_id)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['model_obligations'] == {
        'two_stage': {'phase': phase, 'outcome': 'selected' if phase == 'settled' else None},
        'async_pointer_present': False,
    }
    assert report['assessment'] == 'model_work_present'
    assert report['replay_authorized'] is False
    record = json.loads(path.read_text())['two_stage_decision']
    for field in ('prepared', 'assessment', 'choice_request', 'choice', 'provider', 'binding'):
        if record[field] is not None:
            assert json.dumps(record[field], sort_keys=True) not in json.dumps(report, sort_keys=True)
    assert {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()} == before


@pytest.mark.parametrize('disposition', ['pending', 'selected'])
def test_async_pointer_and_old_checkpoint(tmp_path, disposition):
    path = tmp_path / 'checkpoint.json'
    memory = CampaignMemory('fixture-session', 'bootstrap_mining')
    memory.async_decision = {
        'schema': 1, 'archive_id': 'a' * 64, 'archive_sha256': 'b' * 64,
        'request_id': 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
        'disposition': disposition,
        'selected_plan_id': 'private-plan' if disposition == 'selected' else None,
        'selected_plan_sha256': 'd' * 64 if disposition == 'selected' else None,
    }
    memory.save(path)
    before = path.read_bytes()
    result = diagnostic(path, memory.session_id)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['assessment'] == 'model_work_present'
    assert report['model_obligations'] == {'two_stage': None, 'async_pointer_present': True}
    assert memory.async_decision['request_id'] not in result.stdout
    assert path.read_bytes() == before
    old = json.loads(before)
    old.pop('two_stage_decision', None)
    old.pop('async_decision')
    path.write_text(json.dumps(old))
    before = path.read_bytes()
    result = diagnostic(path, memory.session_id)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['assessment'] == 'no_pending_action'
    assert report['model_obligations'] == {'two_stage': None, 'async_pointer_present': False}
    assert path.read_bytes() == before


def test_stale_snapshot_remains_primary_with_model_work(tmp_path, monkeypatch):
    loop, backend, path = campaign(tmp_path, monkeypatch)
    save = loop._save

    class PowerLoss(BaseException):
        pass

    def crash():
        save()
        if loop.memory.two_stage_decision and loop.memory.two_stage_decision['phase'] == 'choice_pending':
            raise PowerLoss()

    monkeypatch.setattr(loop, '_save', crash)
    with pytest.raises(PowerLoss):
        loop.step()
    snapshot = backend.observe().for_jev()
    data = json.loads(path.read_text())
    data['last_tick'] = snapshot['tick'] + 1
    path.write_text(json.dumps(data))
    snap_path = tmp_path / 'snapshot.json'
    snap_path.write_text(json.dumps(snapshot))
    before = (path.read_bytes(), snap_path.read_bytes())
    result = diagnostic(path, backend.session_id, '--snapshot', str(snap_path))
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['assessment'] == 'stale_observation'
    assert report['model_obligations']['two_stage']['phase'] == 'choice_pending'
    assert report['replay_authorized'] is False
    assert (path.read_bytes(), snap_path.read_bytes()) == before


def test_selected_attempt_finalized_at_plan_commit(tmp_path, monkeypatch):
    from test_supervisor_two_stage_obligations498 import _campaign
    loop, backend, path = _campaign(tmp_path, monkeypatch)
    from dataclasses import replace
    candidates = loop._work_candidates
    loop._work_candidates = lambda snapshot: (
        [replace(plan, goal=loop.memory.active_goal) for plan in candidates(snapshot)[0]], '')
    save = loop._save

    class Committed(BaseException):
        pass

    def capture_commit():
        save()
        record = loop.memory.two_stage_decision
        attempts = (loop.memory.blocked_recovery or {}).get('attempts', [])
        if record and record['phase'] == 'settled' and attempts[-1]['outcome'] == 'selected':
            raise Committed()

    monkeypatch.setattr(loop, '_save', capture_commit)
    with pytest.raises(Committed):
        loop.step()
    from jev_factorio.memory import load_checkpoint
    load_checkpoint(path, backend.session_id, 'rocket_launch')
    result = subprocess.run(
        [sys.executable, '-m', 'jev_factorio.diagnostics', str(path),
         '--session-id', backend.session_id, '--target', 'rocket_launch'],
        capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['model_obligations']['two_stage'] == {'phase': 'settled', 'outcome': 'selected'}
    assert report['assessment'] == 'no_pending_action'


@pytest.mark.parametrize('variant,expected', [
    ('terminal', 'no_pending_action'),
    ('pending', 'model_work_present'),
    ('mismatched', 'model_work_present'),
    ('legacy_pending', 'model_work_present'),
])
def test_verified_archived_outer_attempts(tmp_path, monkeypatch, variant, expected):
    from test_supervisor_two_stage_obligations498 import (
        _campaign, _archive_outer_attempt, _rewrite_archived_attempt, LiveClient,
    )
    loop, backend, path = _campaign(tmp_path, monkeypatch, client=LiveClient(confidence=0.37))
    loop.step()
    value = json.loads(path.read_text())
    if variant == 'legacy_pending':
        value['two_stage_decision'] = None
        archived = _archive_outer_attempt(
            value, path, rows=value['blocked_recovery']['attempts'][:1], drop_outcome=True)
    else:
        archived = _archive_outer_attempt(value, path, rows=value['blocked_recovery']['attempts'])
        if variant == 'pending':
            _rewrite_archived_attempt(archived, path, lambda row: row.update(outcome='pending'))
        elif variant == 'mismatched':
            _rewrite_archived_attempt(archived, path, lambda row: row.update(outcome='failed'))
    path.write_text(json.dumps(archived))
    before = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    result = subprocess.run(
        [sys.executable, '-m', 'jev_factorio.diagnostics', str(path),
         '--session-id', backend.session_id, '--target', 'rocket_launch'],
        capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report['assessment'] == expected
    assert report['replay_authorized'] is False
    assert {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()} == before


@pytest.mark.parametrize('with_pointer', [False, True])
def test_offline_cli_without_fcntl(tmp_path, with_pointer):
    path = tmp_path / 'checkpoint.json'
    memory = CampaignMemory('fixture-session', 'bootstrap_mining')
    if with_pointer:
        memory.async_decision = {
            'schema': 1, 'archive_id': 'a' * 64, 'archive_sha256': 'b' * 64,
            'request_id': 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
            'disposition': 'pending', 'selected_plan_id': None,
            'selected_plan_sha256': None,
        }
    memory.save(path)
    code = ("import runpy, sys; sys.modules['fcntl'] = None; "
            "sys.argv = ['jev_factorio.diagnostics', *sys.argv[1:]]; "
            "runpy.run_module('jev_factorio.diagnostics', run_name='__main__')")
    result = subprocess.run(
        [sys.executable, '-c', code, str(path), '--session-id', memory.session_id,
         '--target', memory.target], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['assessment'] == (
        'model_work_present' if with_pointer else 'no_pending_action')


@pytest.mark.parametrize('damage', ['missing', 'corrupt'])
def test_initial_archive_verification_rejects_capture(tmp_path, monkeypatch, damage):
    from test_supervisor_two_stage_obligations498 import _campaign, _archive_outer_attempt, LiveClient
    loop, backend, path = _campaign(tmp_path, monkeypatch, client=LiveClient(confidence=0.37))
    loop.step()
    value = json.loads(path.read_text())
    archived = _archive_outer_attempt(value, path, rows=value['blocked_recovery']['attempts'])
    path.write_text(json.dumps(archived))
    segment = next(tmp_path.rglob('segment-*.json'))
    if damage == 'missing':
        segment.unlink()
    else:
        segment.write_bytes(b'corrupt')
    result = subprocess.run(
        [sys.executable, '-m', 'jev_factorio.diagnostics', str(path),
         '--session-id', backend.session_id, '--target', 'rocket_launch'],
        capture_output=True, text=True, timeout=20)
    assert result.returncode == 2
    assert result.stdout == ''
    assert 'Invalid or incompatible captured evidence' in result.stderr


def test_later_archive_check_failure_is_unresolved(monkeypatch):
    from jev_factorio.diagnostics import reconciliation_report
    from jev_factorio.supervisor import Supervisor

    def failed_check(*args):
        raise OSError('archive became unavailable')

    monkeypatch.setattr(Supervisor, '_outer_attempt_rows', failed_check)
    report = reconciliation_report(CampaignMemory('fixture-session', 'bootstrap_mining'))
    assert report['assessment'] == 'model_work_present'
