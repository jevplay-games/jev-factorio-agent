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
    assert report['assessment'] == ('no_pending_action' if phase == 'settled' else 'model_work_present')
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
