import asyncio
import json
from dataclasses import asdict
import pytest

from jev_factorio.memory import CampaignMemory, load_checkpoint_bytes
from jev_factorio.native_owner_completion import CompletionRefused, check_completion
from jev_factorio.supervisor import atomic_json
from test_supervisor_two_stage_obligations498 import (
    _archive_outer_attempt, _campaign, _checkpoint_at_phase,
)
from test_two_stage_controller import LiveClient


def check(path, raw, value):
    return check_completion(path, raw, value['session_id'], value['target'])


def save(path, value):
    atomic_json(path, value)
    return path.read_bytes()


def unchanged(path, raw, value, *, allowed):
    receipt = path.parent / 'receipt.json'
    receipt.write_bytes(b'original receipt')
    for _ in range(2):
        if allowed:
            check(path, raw, value)
        else:
            with pytest.raises(CompletionRefused):
                check(path, raw, value)
        assert path.read_bytes() == raw
        assert receipt.read_bytes() == b'original receipt'


def test_idle_and_status_identity_and_bad_bytes(tmp_path):
    path = tmp_path / 'checkpoint.json'
    value = asdict(CampaignMemory('session', 'rocket_launch', status='completed'))
    raw = save(path, value)
    unchanged(path, raw, value, allowed=True)
    for session, target in [('wrong', value['target']), ('session', 'wrong')]:
        with pytest.raises(CompletionRefused):
            check_completion(path, raw, session, target)
    for status in ('running', 'blocked', 'uncertain'):
        value['status'] = status
        raw = save(path, value)
        unchanged(path, raw, value, allowed=False)
    path.write_bytes(b'{')
    with pytest.raises(CompletionRefused):
        check(path, b'{', value)
    with pytest.raises(CompletionRefused):
        check(path, b'different', value)
    path.unlink()
    with pytest.raises(CompletionRefused):
        check(path, b'{', value)


def test_async_response_awaiting_reconciliation(tmp_path):
    from test_async_controller import _controller, _InjectedCrash, _interrupt_before_plan_checkpoint

    loop, _, _ = _controller(tmp_path)
    _interrupt_before_plan_checkpoint(loop)
    with pytest.raises(_InjectedCrash):
        asyncio.run(loop.step_async())

    path = tmp_path / 'campaign.json'
    value = json.loads(path.read_bytes())
    value['status'] = 'completed'
    raw = save(path, value)
    loaded = load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    assert loaded.active_plan is None
    assert loaded.async_decision['disposition'] == 'pending'
    unchanged(path, raw, value, allowed=False)


@pytest.mark.parametrize('disposition', ['pending', 'no_action'])
def test_idle_checkpoint_with_retained_async_pointer_and_no_archive(tmp_path, disposition):
    path = tmp_path / 'checkpoint.json'
    value = asdict(CampaignMemory('session', 'rocket_launch', status='completed'))
    value['async_decision'] = {
        'schema': 1, 'archive_id': 'a' * 64, 'archive_sha256': 'b' * 64,
        'request_id': '12345678-1234-4234-8234-123456789abc',
        'disposition': disposition, 'selected_plan_id': None, 'selected_plan_sha256': None,
    }
    raw = save(path, value)
    load_checkpoint_bytes(raw, 'session', 'rocket_launch', checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)


def test_real_assessment_pending_only_status_changed(tmp_path, monkeypatch):
    value = _checkpoint_at_phase(tmp_path, monkeypatch, 'assessment_pending')
    value['status'] = 'completed'
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    loaded = load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    assert loaded.two_stage_decision['phase'] == 'assessment_pending'
    unchanged(path, raw, value, allowed=False)


def test_settlement_before_outer_disposition(tmp_path, monkeypatch):
    value = _checkpoint_at_phase(tmp_path, monkeypatch, 'settled')
    value['status'] = 'completed'
    assert value['blocked_recovery']['attempts'][-1]['outcome'] == 'pending'
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    unchanged(path, raw, value, allowed=False)


def test_archived_exact_settlement_and_bad_archive(tmp_path, monkeypatch):
    loop, backend, path = _campaign(tmp_path, monkeypatch, client=LiveClient(confidence=0.37))
    loop.step()
    value = json.loads(path.read_bytes())
    assert value['two_stage_decision']['phase'] == 'settled'
    value = _archive_outer_attempt(value, path, rows=value['blocked_recovery']['attempts'])
    value['status'] = 'completed'
    raw = save(path, value)
    segment = next(path.parent.glob('checkpoint.json.blocked-recovery*/*'))
    segment_raw = segment.read_bytes()
    from jev_factorio.blocked_recovery_archive import VerifiedAttemptArchive
    closed = []
    original_close = VerifiedAttemptArchive.close

    def close(index):
        closed.append(1)
        original_close(index)

    monkeypatch.setattr(VerifiedAttemptArchive, 'close', close)
    unchanged(path, raw, value, allowed=True)
    assert len(closed) >= 4  # typed loader and supervisor each close their indexes
    assert segment.read_bytes() == segment_raw
    value['status'] = 'running'
    running_raw = save(path, value)
    count = len(closed)
    unchanged(path, running_raw, value, allowed=False)
    assert len(closed) >= count + 2
    value['status'] = 'completed'
    raw = save(path, value)
    segment.write_bytes(segment_raw + b' ')
    unchanged(path, raw, value, allowed=False)
    segment.unlink()
    unchanged(path, raw, value, allowed=False)


def test_native_pending_and_reservations(tmp_path):
    from jev_factorio.skills import Plan, Step
    from jev_factorio.telemetry import make_attempt

    path = tmp_path / 'checkpoint.json'
    plan = Plan('retained-plan', 'rocket_launch', 'Retained action',
                (Step('mine_iron', 'inventory', 'iron-ore', 1),))
    memory = CampaignMemory('session', 'rocket_launch', status='completed',
                            active_goal='rocket_launch', active_plan=asdict(plan), last_tick=1)
    memory.pending = {'started_tick': 1, 'polls': 0, 'action': 'mine_iron', 'dispatch': 'ambiguous'}
    memory.attempt = make_attempt(memory.session_id, memory.target, memory.active_plan, 0, memory.pending)
    value = asdict(memory)
    raw = save(path, value)
    load_checkpoint_bytes(raw, 'session', 'rocket_launch', checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)
    memory.pending = memory.attempt = memory.active_plan = None
    memory.reservations = {'factory:factory_insert:recipe:copper-plate': {'copper-ore': 3}}
    value = asdict(memory)
    raw = save(path, value)
    load_checkpoint_bytes(raw, 'session', 'rocket_launch', checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)


def test_background_work(tmp_path):
    from types import SimpleNamespace
    from test_supervisor import background_checkpoint

    path = tmp_path / 'checkpoint.json'
    supervisor = SimpleNamespace(config=SimpleNamespace(session_id='session', checkpoint=path))
    value = background_checkpoint(supervisor)
    raw = save(path, value)
    load_checkpoint_bytes(raw, 'session', 'rocket_launch', checkpoint_path=path)
    value['status'] = 'completed'
    raw = save(path, value)
    unchanged(path, raw, value, allowed=False)


def test_changed_during_validation_is_refused(tmp_path, monkeypatch):
    import jev_factorio.native_owner_completion as gate

    path = tmp_path / 'checkpoint.json'
    value = asdict(CampaignMemory('session', 'rocket_launch', status='completed'))
    raw = save(path, value)
    original = gate.Supervisor.has_unresolved_work

    def changed(checkpoint, checkpoint_path):
        result = original(checkpoint, checkpoint_path)
        checkpoint_path.write_bytes(b'changed')
        return result

    monkeypatch.setattr(gate.Supervisor, 'has_unresolved_work', changed)
    with pytest.raises(CompletionRefused):
        check(path, raw, value)


@pytest.mark.parametrize('kind', ['coal', 'solid'])
def test_funding_hold_between_verified_actions_and_release(tmp_path, kind):
    if kind == 'coal':
        from test_coal_kit_funding import Backend, controller
        backend = Backend()
        loop = controller(backend, tmp_path)
    else:
        from test_solid_kit_acquisition import kit_loop
        loop, backend = kit_loop(tmp_path)
    result = loop.step()
    assert result['verified'], result
    assert getattr(loop.memory, kind + '_funding') is not None
    assert loop.memory.active_plan is None and loop.memory.pending is None
    path = backend.checkpoint
    value = json.loads(path.read_bytes())
    assert not value['reservations']
    value['status'] = 'completed'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)

    for _ in range(30):
        result = loop.step()
        assert result['verified'], result
        loop._observe()
        if getattr(loop.memory, kind + '_funding') is None:
            break
    assert getattr(loop.memory, kind + '_funding') is None
    owners = getattr(loop.memory, kind + '_commitments')
    assert sum(len(owner['parts']) for owner in owners.values()) == 1
    total = sum(len(owner['steps']) + len(owner.get('corridor', [])) for owner in owners.values())
    for paid in range(1, total + 1):
        if paid > 1:
            result = loop.step()
            assert result['verified'], result
            if paid < total:
                continue
            loop._observe()
        loop.memory.save(path)
        value = json.loads(path.read_bytes())
        value['status'] = 'completed'
        raw = save(path, value)
        loaded = load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
        assert loaded.active_plan is None and loaded.pending is None and not loaded.reservations
        assert getattr(loaded, kind + '_funding') is None
        assert sum(len(owner['parts']) for field in ('solid_commitments', 'coal_commitments')
                   for owner in value.get(field, {}).values()) == paid
        unchanged(path, raw, value, allowed=paid == total)

    if kind == 'coal':
        # Both sources are paid but one receiving corridor is missing.
        value['solid_commitments'].popitem()
        raw = save(path, value)
        load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
        unchanged(path, raw, value, allowed=False)


@pytest.mark.parametrize('kind, missing', [
    ('input', 'drill'), ('input', 'belt:2'), ('output', 'inserter'), ('outpost', 'drill'),
    ('successor_input', 'drill'), ('successor_output', 'inserter'),
])
def test_retained_construction_receipts(tmp_path, kind, missing):
    from test_acceptance_regression_gates import successor_boundary, GROWTH
    from test_cross_family_paid_identity import _input_memory, _output_owner, _outpost_memory

    if kind.startswith('successor_'):
        value, _ = successor_boundary()
        parts = value['successor_receipts'][GROWTH][kind.removeprefix('successor_')]
    else:
        memory = _outpost_memory() if kind == 'outpost' else _input_memory()
        if kind == 'output':
            memory.output_commitments = _output_owner()
        value = asdict(memory)
        parts = next(iter(value[kind + '_commitments'].values()))['parts']
    value['status'] = 'completed'
    path = tmp_path / 'checkpoint.json'
    unchanged(path, save(path, value), value, allowed=True)
    del parts[missing]
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)


def test_capital_hold_and_release(tmp_path):
    from test_capital_investments import Backend, scenario, make_loop, offer

    data, state = scenario()
    backend = Backend(data, state)
    path = tmp_path / 'capital.json'
    loop = make_loop(backend, path, primary=lambda s: offer(data, s))
    for _ in range(5):
        result = loop.step()
        assert result['verified'], result
        backend.advance()
    assert loop.memory.capital_investment is not None
    value = json.loads(path.read_bytes())
    assert value['active_plan'] is None and value['pending'] is None and not value['reservations']
    value['status'] = 'completed'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)
    backend.advance(produce=True)
    loop._observe()
    assert loop.memory.capital_investment is None
    loop.memory.save(path)
    value = json.loads(path.read_bytes())
    value['status'] = 'completed'
    raw = save(path, value)
    unchanged(path, raw, value, allowed=True)


@pytest.mark.parametrize('status', ['active', 'paused', 'qualified'])
def test_successor_project_holds_and_qualified_receipts(tmp_path, status):
    from test_acceptance_regression_gates import successor_boundary, GROWTH

    value, _ = successor_boundary()
    value['status'] = 'completed'
    value['successor_projects'][GROWTH]['status'] = status
    path = tmp_path / 'successor.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=status == 'qualified')


@pytest.mark.parametrize('section, changes', [
    ('use', {}),
    ('qualification', {}),
    ('project', {'source_unit': 999}),
    ('project', {'predecessor_unit': 17}),
    ('receipt', {'input_layout': 'another-layout'}),
    ('use', {'source_unit': 999}),
    ('use', {'input_layout': 'another-layout'}),
    ('use', {'finished': 2}),
    ('use', {'outputs': {}}),
    ('use', {'quantity': 2}),
    ('use', {'completed_tick': 108001}),
    ('qualification', {'source_unit': 999}),
    ('qualification', {'input_layout': 'another-layout'}),
    ('qualification', {'use_job_id': 'another-job'}),
    ('qualification', {'positive_samples': 2}),
    ('qualification', {'produced': 2}),
    ('qualification', {'first_tick': 301}),
    ('qualification', {'last_progress_tick': 34499}),
    ('qualification', {'max_observation_gap': 1801}),
    ('qualification', {'last_tick': 108001, 'last_progress_tick': 108001}),
    ('project', {'started_tick': 301, 'deadline_tick': 216301}),
])
def test_qualified_successor_requires_consistent_proof(tmp_path, section, changes):
    from test_acceptance_regression_gates import successor_boundary, GROWTH

    value, _ = successor_boundary()
    value['status'] = 'completed'
    receipt = value['successor_receipts'][GROWTH]
    if section == 'project':
        value['successor_projects'][GROWTH].update(changes)
    elif section == 'receipt':
        receipt.update(changes)
    elif changes:
        receipt[section].update(changes)
    else:
        receipt[section].clear()
    path = tmp_path / 'successor.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)
