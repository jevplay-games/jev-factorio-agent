import asyncio
import json
from copy import deepcopy
from dataclasses import asdict, replace
import pytest

from jev_factorio.backends.mock import MockBackend
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.memory import CampaignMemory, load_checkpoint_bytes
from jev_factorio.native_owner_completion import CompletionRefused, check_completion
from jev_factorio.planning.goals import goal_order
from jev_factorio.state import GameSnapshot
from jev_factorio.supervisor import atomic_json
from input_routes_fixtures import SOURCE, fixture as input_fixture, full as full_input
from test_acceptance_regression_gates import GROWTH, successor_boundary as _synthetic_successor_boundary
from test_cross_family_paid_identity import (
    _input_memory as _synthetic_input_memory, _output_owner as _synthetic_output_owner,
)
from test_supervisor_two_stage_obligations498 import (
    _archive_outer_attempt, _campaign, _checkpoint_at_phase,
)
from test_two_stage_controller import LiveClient


def check(path, raw, value, *, input_observation=None):
    return check_completion(path, raw, value['session_id'], value['target'], input_observation=input_observation)


def save(path, value):
    atomic_json(path, value)
    return path.read_bytes()


def geometry_observation(value):
    """Synthetic native evidence for tests whose subject is another guard."""
    from jev_factorio import input_routes, output_buffers
    tick = value['last_tick']
    session = value['session_id']
    inputs = deepcopy(value.get('input_commitments', {}))
    outputs = deepcopy(value.get('output_commitments', {}))
    for source, project in value.get('successor_projects', {}).items():
        receipt = value['successor_receipts'][source]
        for owners, kind in ((inputs, 'input'), (outputs, 'output')):
            owners[source] = dict(source_unit=project['source_unit'], layout=receipt[kind + '_layout'],
                                  parts=deepcopy(receipt[kind]))
    entities, input_rows, output_rows = {}, {}, {}
    for index, source in enumerate(sorted(set(inputs) | set(outputs))):
        unit = (inputs.get(source) or outputs[source])['source_unit']
        base = 1000 + index * 100
        entities[source] = dict(name='stone-furnace', unit_number=unit,
                                position={'x': base, 'y': 1030})
        if source in inputs:
            saved = inputs[source]
            try:
                order = input_routes.layout_parts(saved['layout'], saved['source_unit'])
            except ValueError:
                order = None
            order = order or ['inserter', 'belt:3', 'belt:2', 'belt:1', 'drill']
            steps = []
            for i, key in enumerate(order):
                point = {'x': base + i * 3 + (0 if key == 'drill' else .5),
                         'y': 1000 + (0 if key == 'drill' else .5)}
                steps.append(dict(part=key, name=input_routes.PARTS[key], position=point, direction=0))
                if key in saved['parts']:
                    paid = saved['parts'][key]
                    entities[paid['role']] = dict(name=input_routes.PARTS[key],
                                                  unit_number=paid['unit_number'], position=point)
            input_rows[source] = dict(source=source, source_unit=saved['source_unit'],
                item=source[7:], ore=input_routes.ORES[source], layout=saved['layout'], steps=steps,
                parts=deepcopy(saved['parts']), state='ready', topology=True, reserve_belts=0, flow={})
        if source in outputs:
            saved = outputs[source]
            for i, (key, paid) in enumerate(saved['parts'].items()):
                entities[paid['role']] = dict(name=output_buffers.PARTS[key], unit_number=paid['unit_number'],
                                             position={'x': base + i * 3 + .5, 'y': 1020.5})
            output_rows[source] = dict(source=source, source_unit=saved['source_unit'], item=source[7:],
                layout=saved['layout'], parts=deepcopy(saved['parts']), state='ready', topology=True,
                chest_role=saved['parts'].get('chest', {}).get('role'))
    for route in value.get('solid_commitments', {}).values():
        for endpoint in (route['source'], route['target']):
            entity = entities.get(endpoint['role'])
            if entity and entity['unit_number'] == endpoint['unit_number']:
                entity['position'] = deepcopy(endpoint['position'])
    routes = (value.get('connector_ownership') or {}).get('routes', {})
    actor = next(iter(routes.values()))['actor_unit'] if routes else 1
    world = next(iter(routes.values())) if routes else value.get('solid_epoch') or next(iter(value.get('outpost_commitments', {}).values()), {})
    runtime = dict(session_id=session, actor_unit=actor, surface_index=world.get('surface_index', 1),
                   force_index=world.get('force_index', 1))
    envelope = lambda rows: dict(protocol=1, session_id=session, tick=tick, sources=rows)
    return GameSnapshot(session_id=session, tick=tick, world_kind='fle', factory={
        'entities': entities, 'input_routes': envelope(input_rows), 'output_buffers': envelope(output_rows),
        'acceptance_runtime': runtime, 'successors': {}})


_AUTO = object()

def unchanged(path, raw, value, *, allowed, input_observation=_AUTO):
    if input_observation is _AUTO:
        input_observation = geometry_observation(value)
    receipt = path.parent / 'receipt.json'
    receipt.write_bytes(b'original receipt')
    for _ in range(2):
        if allowed:
            check(path, raw, value, input_observation=input_observation)
        else:
            with pytest.raises(CompletionRefused):
                check(path, raw, value, input_observation=input_observation)
        assert path.read_bytes() == raw
        assert receipt.read_bytes() == b'original receipt'


def complete_fixture(value):
    # Supply milestone evidence so obligation tests exercise their own guards.
    value['last_tick'] = max(0, value['last_tick'])
    value['completed_goals'] = dict.fromkeys(goal_order(value['target']), value['last_tick'])
    value['status'] = 'completed'


def set_native_roles(inputs, outputs, unit):
    for part, paid in inputs.items():
        paid['role'] = f'input:{unit}:{part}'
    outputs['chest']['role'] = f'output-chest:{unit}'
    outputs['inserter']['role'] = f'output-arm:{unit}'


def _output_owner(**kwargs):
    owners = _synthetic_output_owner(**kwargs)
    for owner in owners.values():
        set_native_roles({}, owner['parts'], owner['source_unit'])
    return owners


def input_with_output():
    memory = _synthetic_input_memory()
    for source, route in memory.input_commitments.items():
        unit = route['source_unit']
        route['layout'] += ':belts:3'
        memory.output_commitments.update(_output_owner(
            source=source, source_unit=unit, unit_start=20, receipt_prefix='iron-output'))
        set_native_roles(route['parts'], memory.output_commitments[source]['parts'], unit)
    return memory


def successor_checkpoint():
    value, _ = _synthetic_successor_boundary()
    receipt = value['successor_receipts'][GROWTH]
    receipt['input_layout'] += ':belts:3'
    for section in ('use', 'qualification'):
        receipt[section]['input_layout'] = receipt['input_layout']
    set_native_roles(receipt['input'], receipt['output'], value['successor_projects'][GROWTH]['source_unit'])
    return value


def test_controller_recorded_target_and_prerequisites(tmp_path, monkeypatch):
    path = tmp_path / 'checkpoint.json'
    backend = MockBackend()
    backend.inv['coal'] = 5
    backend.entities = ['burner-mining-drill@iron-ore', 'wooden-chest']
    backend.fuel, backend.output = 5, 5
    loop = HierarchicalLoop(backend, target='rocket_launch', policy='deterministic',
                            checkpoint=str(path), tick_seconds=0)
    snapshot = loop._observe()
    loop._refresh_goals(snapshot)
    loop._save()
    running = json.loads(path.read_bytes())
    assert running['status'] == 'running'
    assert set(running['completed_goals']) == {'stockpile_fuel', 'bootstrap_mining'}

    # Feed the launch observation to the real controller and capture what it saves.
    monkeypatch.setattr(backend, 'observe', lambda: replace(
        snapshot, tick=snapshot.tick + 1, victory=True, victory_source='native:base-game-rocket-launch'))
    loop.step()
    raw = path.read_bytes()
    completed = json.loads(raw)
    assert completed['status'] == 'completed'
    assert completed['completed_goals']['rocket_launch'] == snapshot.tick + 1
    unchanged(path, raw, completed, allowed=True)

    # The typed loader accepts a status-only change before the launch.
    forged = dict(running, status='completed')
    raw = save(path, forged)
    load_checkpoint_bytes(raw, forged['session_id'], forged['target'], checkpoint_path=path)
    unchanged(path, raw, forged, allowed=False)
    for prerequisite in ('stockpile_fuel', 'bootstrap_mining'):
        missing = deepcopy(completed)
        del missing['completed_goals'][prerequisite]
        raw = save(path, missing)
        load_checkpoint_bytes(raw, missing['session_id'], missing['target'], checkpoint_path=path)
        unchanged(path, raw, missing, allowed=False)


@pytest.mark.parametrize('ticks, allowed', [
    ((100, 150, 200), True),
    ((200, 200, 200), True),
    ((150, 100, 200), False),
    ((100, 200, 150), False),
])
def test_milestone_ticks_follow_prerequisites(tmp_path, ticks, allowed):
    value = asdict(CampaignMemory('session', 'rocket_launch', last_tick=200))
    complete_fixture(value)
    value['completed_goals'] = dict(zip(goal_order(value['target']), ticks))
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=allowed)


def test_idle_and_status_identity_and_bad_bytes(tmp_path):
    path = tmp_path / 'checkpoint.json'
    value = asdict(CampaignMemory('session', 'rocket_launch'))
    complete_fixture(value)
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


@pytest.mark.parametrize('key, hidden', [
    (b'"status"', b'"running"'),
    (b'"async_decision"', b'{"disposition":"pending"}'),
    (b'"source_unit"', b'999'),
])
def test_duplicate_checkpoint_keys(tmp_path, key, hidden):
    value = asdict(input_with_output())
    complete_fixture(value)
    path = tmp_path / 'checkpoint.json'
    original = save(path, value)
    raw = original.replace(key, key + b':' + hidden + b',' + key, 1)
    assert raw != original and json.loads(raw) == value
    path.write_bytes(raw)
    unchanged(path, raw, value, allowed=False)


def test_async_response_awaiting_reconciliation(tmp_path):
    from test_async_controller import _controller, _InjectedCrash, _interrupt_before_plan_checkpoint

    loop, _, _ = _controller(tmp_path)
    _interrupt_before_plan_checkpoint(loop)
    with pytest.raises(_InjectedCrash):
        asyncio.run(loop.step_async())

    path = tmp_path / 'campaign.json'
    value = json.loads(path.read_bytes())
    complete_fixture(value)
    raw = save(path, value)
    loaded = load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    assert loaded.active_plan is None
    assert loaded.async_decision['disposition'] == 'pending'
    unchanged(path, raw, value, allowed=False)


@pytest.mark.parametrize('disposition', ['pending', 'no_action'])
def test_idle_checkpoint_with_retained_async_pointer_and_no_archive(tmp_path, disposition):
    path = tmp_path / 'checkpoint.json'
    value = asdict(CampaignMemory('session', 'rocket_launch'))
    complete_fixture(value)
    value['async_decision'] = {
        'schema': 1, 'archive_id': 'a' * 64, 'archive_sha256': 'b' * 64,
        'request_id': '12345678-1234-4234-8234-123456789abc',
        'disposition': disposition, 'selected_plan_id': None, 'selected_plan_sha256': None,
    }
    raw = save(path, value)
    load_checkpoint_bytes(raw, 'session', 'rocket_launch', checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)


def test_real_assessment_pending_blocks_completion(tmp_path, monkeypatch):
    value = _checkpoint_at_phase(tmp_path, monkeypatch, 'assessment_pending')
    complete_fixture(value)
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    loaded = load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    assert loaded.two_stage_decision['phase'] == 'assessment_pending'
    unchanged(path, raw, value, allowed=False)


def test_settlement_before_outer_disposition(tmp_path, monkeypatch):
    value = _checkpoint_at_phase(tmp_path, monkeypatch, 'settled')
    complete_fixture(value)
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
    complete_fixture(value)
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
    complete_fixture(value)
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
    memory = CampaignMemory('session', 'rocket_launch', active_goal='rocket_launch', active_plan=asdict(plan), last_tick=1)
    memory.pending = {'started_tick': 1, 'polls': 0, 'action': 'mine_iron', 'dispatch': 'ambiguous'}
    memory.attempt = make_attempt(memory.session_id, memory.target, memory.active_plan, 0, memory.pending)
    value = asdict(memory)
    complete_fixture(value)
    raw = save(path, value)
    load_checkpoint_bytes(raw, 'session', 'rocket_launch', checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)
    memory.pending = memory.attempt = memory.active_plan = None
    memory.reservations = {'factory:factory_insert:recipe:copper-plate': {'copper-ore': 3}}
    value = asdict(memory)
    complete_fixture(value)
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
    complete_fixture(value)
    raw = save(path, value)
    unchanged(path, raw, value, allowed=False)


def test_changed_during_validation_is_refused(tmp_path, monkeypatch):
    import jev_factorio.native_owner_completion as gate

    path = tmp_path / 'checkpoint.json'
    value = asdict(CampaignMemory('session', 'rocket_launch'))
    complete_fixture(value)
    raw = save(path, value)
    original = gate.Supervisor.has_unresolved_work

    def changed(checkpoint, checkpoint_path):
        result = original(checkpoint, checkpoint_path)
        checkpoint_path.write_bytes(b'changed')
        return result

    monkeypatch.setattr(gate.Supervisor, 'has_unresolved_work', changed)
    with pytest.raises(CompletionRefused):
        check(path, raw, value)
    assert path.read_bytes() == b'changed'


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
    complete_fixture(value)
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
        complete_fixture(value)
        raw = save(path, value)
        loaded = load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
        assert loaded.active_plan is None and loaded.pending is None and not loaded.reservations
        assert getattr(loaded, kind + '_funding') is None
        assert sum(len(owner['parts']) for field in ('solid_commitments', 'coal_commitments')
                   for owner in value.get(field, {}).values()) == paid
        unchanged(path, raw, value, allowed=paid == total)

    if kind == 'coal':
        for corridors in (value['solid_commitments'], {}):
            absent = dict(value, coal_commitments={}, solid_commitments=corridors)
            raw = save(path, absent)
            load_checkpoint_bytes(raw, absent['session_id'], absent['target'], checkpoint_path=path)
            unchanged(path, raw, absent, allowed=not corridors)

        source = next(iter(value['solid_commitments'].values()))['source']
        for field, replacement in [('unit_number', 999999), ('name', 'steel-chest'),
                                   ('recipe', 'iron-plate')]:
            original = source[field]
            source[field] = replacement
            raw = save(path, value)
            load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
            unchanged(path, raw, value, allowed=False)
            source[field] = original
        # Both sources are paid but one receiving corridor is missing.
        value['solid_commitments'].popitem()
        raw = save(path, value)
        load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
        unchanged(path, raw, value, allowed=False)


@pytest.mark.parametrize('kind, missing', [
    ('input', 'drill'), ('input', 'belt:2'), ('input', 'belt:3'),
    ('output', 'inserter'), ('outpost', 'drill'),
    ('successor_input', 'drill'), ('successor_input', 'belt:3'),
    ('successor_output', 'inserter'), ('successor_mirror', 'belt:3'),
])
def test_retained_construction_receipts(tmp_path, kind, missing):
    from test_cross_family_paid_identity import _outpost_memory

    if kind.startswith('successor_'):
        value = successor_checkpoint()
        receipt = value['successor_receipts'][GROWTH]
        if kind == 'successor_mirror':
            parts = receipt['input']
            value['input_commitments'][GROWTH] = {
                'layout': receipt['input_layout'], 'source_unit': 17, 'parts': parts,
            }
        else:
            parts = receipt[kind.removeprefix('successor_')]
    else:
        memory = _outpost_memory() if kind == 'outpost' else input_with_output()
        if kind == 'output':
            memory.input_commitments.clear()
        value = asdict(memory)
        parts = next(iter(value[kind + '_commitments'].values()))['parts']
    complete_fixture(value)
    path = tmp_path / 'checkpoint.json'
    unchanged(path, save(path, value), value, allowed=True)
    del parts[missing]
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)


@pytest.mark.parametrize('successor', [False, True])
def test_legacy_input_needs_independent_layout_evidence(tmp_path, successor):
    if successor:
        value, record = _synthetic_successor_boundary()
        observation = GameSnapshot(**record['after_state'])
        source = GROWTH
        receipt = value['successor_receipts'][source]
        layout = 'input:17:joint'
        receipt['input_layout'] = layout
        for section in ('use', 'qualification'):
            receipt[section]['input_layout'] = layout
        parts = receipt['input']
        set_native_roles(parts, receipt['output'], 17)
    else:
        memory = input_with_output()
        state = full_input(input_fixture())
        observation = GameSnapshot(tick=state.tick, session_id=state.session_id, factory=state.factory)
        source = SOURCE
        route = memory.input_commitments[source]
        layout = route['layout'] = route['layout'].removesuffix(':belts:3')
        value = asdict(memory)
        parts = value['input_commitments'][source]['parts']

    observation.world_kind = 'fle'
    row = observation.factory['input_routes']['sources'][source]
    row['layout'] = layout
    entities = observation.factory['entities']
    for key, paid in row['parts'].items():
        role = f'input:17:{key}'
        entities[role] = entities.pop(paid['role'])
        paid['role'] = role

    complete_fixture(value)
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    extra = geometry_observation(value)
    observation.factory['acceptance_runtime'] = extra.factory['acceptance_runtime']
    observation.factory['output_buffers'] = extra.factory['output_buffers']
    for role, entity in extra.factory['entities'].items():
        if role.startswith('output-'):
            observation.factory['entities'][role] = entity
    unchanged(path, raw, value, allowed=False, input_observation=None)
    unchanged(path, raw, value, allowed=True, input_observation=observation)
    for unrelated in (replace(observation, world_kind='mock'), replace(observation, session_id='other')):
        unchanged(path, raw, value, allowed=False, input_observation=unrelated)
    stale = deepcopy(observation)
    stale.tick -= 1
    stale.factory['input_routes']['tick'] = stale.tick
    unchanged(path, raw, value, allowed=False, input_observation=stale)
    row['layout'] = 'input:17:2'
    unchanged(path, raw, value, allowed=False, input_observation=observation)
    row['layout'] = layout
    replaced_entity = deepcopy(observation)
    replaced_entity.factory['entities']['input:17:belt:3']['unit_number'] += 1000
    unchanged(path, raw, value, allowed=False, input_observation=replaced_entity)
    del parts['belt:3']
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False, input_observation=observation)


@pytest.mark.parametrize('unit, allowed', [(17, True), (3000, False)])
def test_input_and_output_share_furnace(tmp_path, unit, allowed):
    memory = input_with_output()
    memory.output_commitments = _output_owner(source='recipe:iron-plate', source_unit=unit)
    value = asdict(memory)
    complete_fixture(value)
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=allowed)


@pytest.mark.parametrize('change', ['missing', 'no_extension', 'other_source'])
def test_ordinary_input_requires_its_output_owner(tmp_path, change):
    value = asdict(input_with_output())
    check_retained_owners(tmp_path, value, allowed=True)
    outputs = value['output_commitments']
    owner = outputs.pop('recipe:iron-plate')
    if change == 'no_extension':
        del value['output_buffers_schema'], value['output_commitments']
    elif change == 'other_source':
        outputs['recipe:copper-plate'] = owner
    check_retained_owners(tmp_path, value, allowed=False)


@pytest.mark.parametrize('family, part, wrong_role', [
    ('input', 'inserter', 'input:29:inserter'),
    ('input', 'drill', 'input:17:belt:4'),
    ('input', 'belt:2', 'input:17:belt:4'),
    ('output', 'chest', 'output-chest:29'),
    ('output', 'inserter', 'output-arm:29'),
    ('output', 'inserter', 'output-inserter:17'),
])
@pytest.mark.parametrize('successor', [False, True])
def test_paid_role_matches_furnace_and_component(tmp_path, family, part, wrong_role, successor):
    if successor:
        value = successor_checkpoint()
        parts = value['successor_receipts'][GROWTH][family]
    else:
        value = asdict(input_with_output())
        parts = value[family + '_commitments']['recipe:iron-plate']['parts']
    check_retained_owners(tmp_path, value, allowed=True)
    parts[part]['role'] = wrong_role
    check_retained_owners(tmp_path, value, allowed=False)


@pytest.mark.parametrize('change', ['wrong_component', 'wrong_corridor', 'renamed_corridor'])
def test_solid_paid_role_matches_endpoints_and_component(tmp_path, change):
    from test_cross_family_paid_identity import _solid_memory

    value = asdict(_solid_memory())
    check_retained_owners(tmp_path, value, allowed=True)
    routes = value['solid_commitments']
    route_id, route = next(iter(routes.items()))
    wrong_id = route_id.replace('5002', '9002')
    if change == 'wrong_component':
        route['parts']['receive']['role'] = f'{route_id}:belt:3'
    elif change == 'wrong_corridor':
        route['parts']['receive']['role'] = f'{wrong_id}:receive'
    else:
        del routes[route_id]
        route['route'] = wrong_id
        routes[wrong_id] = route
        for key, part in route['parts'].items():
            part['role'] = f'{wrong_id}:{key}'
    check_retained_owners(tmp_path, value, allowed=False)


@pytest.mark.parametrize('part', ['drill', 'belt:1', 'inserter'])
def test_successor_input_cannot_reuse_predecessor(tmp_path, part):
    value = successor_checkpoint()
    complete_fixture(value)
    predecessor = value['successor_projects'][GROWTH]['predecessor_unit']
    value['successor_receipts'][GROWTH]['input'][part]['unit_number'] = predecessor
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)


def check_retained_owners(tmp_path, value, *, allowed):
    complete_fixture(value)
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    # Each capture passes the typed loader on its own.
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=allowed)


@pytest.mark.parametrize('part', [None, 'chest', 'inserter'])
def test_successor_requires_output_extension(tmp_path, part):
    value = successor_checkpoint()
    del value['output_buffers_schema'], value['output_commitments']
    if part:
        predecessor = value['successor_projects'][GROWTH]['predecessor_unit']
        value['successor_receipts'][GROWTH]['output'][part]['unit_number'] = predecessor
    check_retained_owners(tmp_path, value, allowed=False)


@pytest.mark.parametrize('family', ['input', 'output'])
@pytest.mark.parametrize('unit, allowed', [(500, True), (3000, False)])
def test_successor_predecessor_matches_recipe_route(tmp_path, family, unit, allowed):
    value = successor_checkpoint()
    value['output_commitments'] = _output_owner(source='recipe:iron-plate', source_unit=unit)
    if family == 'input':
        route = input_with_output().input_commitments['recipe:iron-plate']
        route.update(source_unit=unit, layout=f'input:{unit}:1:belts:3')
        for number, (part, paid) in enumerate(route['parts'].items(), 4000):
            paid.update(unit_number=number, role=f'input:{unit}:{part}', receipt=f'old:{part}')
        value['input_commitments']['recipe:iron-plate'] = route
    check_retained_owners(tmp_path, value, allowed=allowed)


@pytest.mark.parametrize('source_unit, allowed', [(3000, True), (100, False)])
def test_cross_role_furnace_identity(tmp_path, source_unit, allowed):
    memory = input_with_output()  # Iron furnace 17, paid input inserter 100.
    memory.output_commitments.update(_output_owner(source_unit=source_unit))
    check_retained_owners(tmp_path, asdict(memory), allowed=allowed)


@pytest.mark.parametrize('source_unit, chest_unit, allowed', [
    (3000, 3100, True), (3000, 500, False), (100, 3100, False), (500, 3100, False),
])
def test_successor_furnaces_and_parts_are_distinct_from_other_routes(
        tmp_path, source_unit, chest_unit, allowed):
    value = successor_checkpoint()  # Predecessor 500, paid input inserter 100.
    value['output_commitments'] = _output_owner(source_unit=source_unit, unit_start=chest_unit)
    check_retained_owners(tmp_path, value, allowed=allowed)


def test_input_component_cannot_claim_furnace_role(tmp_path):
    memory = input_with_output()
    route = memory.input_commitments['recipe:iron-plate']
    route['parts']['drill']['role'] = 'recipe:iron-plate'
    check_retained_owners(tmp_path, asdict(memory), allowed=False)


@pytest.mark.parametrize('family', ['outpost', 'solid', 'source', 'target'])
def test_non_furnace_components_cannot_claim_furnace_unit(tmp_path, family):
    from test_cross_family_paid_identity import _outpost_memory, _solid_memory

    if family == 'outpost':
        memory = _outpost_memory()
        component = memory.outpost_commitments['iron-ore']['parts']['chest']
    else:
        memory = _solid_memory()
        route = next(iter(memory.solid_commitments.values()))
        component = route['parts']['receive'] if family == 'solid' else route[family]
    memory.output_commitments = _output_owner(source_unit=component['unit_number'])
    check_retained_owners(tmp_path, asdict(memory), allowed=False)


@pytest.mark.parametrize('side', ['source', 'target'])
@pytest.mark.parametrize('match', ['neither', 'unit', 'role', 'both'])
def test_solid_assembler_and_paid_chest(tmp_path, side, match):
    from test_cross_family_paid_identity import _solid_memory

    memory = _solid_memory()
    endpoint = next(iter(memory.solid_commitments.values()))[side]
    memory.output_commitments = _output_owner()
    chest = memory.output_commitments['recipe:copper-plate']['parts']['chest']
    if match in ('unit', 'both'):
        chest['unit_number'] = endpoint['unit_number']
    if match in ('role', 'both'):
        chest['role'] = endpoint['role']
    # Even matching identifiers cannot make a wooden chest an assembler.
    check_retained_owners(tmp_path, asdict(memory), allowed=match == 'neither')


@pytest.mark.parametrize('name', ['wooden-chest', 'steel-chest'])
def test_solid_source_references_paid_chest(tmp_path, name):
    from test_cross_family_paid_identity import _solid_memory

    memory = _solid_memory()
    source = next(iter(memory.solid_commitments.values()))['source']
    memory.output_commitments = _output_owner()
    chest = memory.output_commitments['recipe:copper-plate']['parts']['chest']
    chest['unit_number'] = source['unit_number']
    source.update(role=chest['role'], name=name, inventory='chest', recipe='')
    memory.solid_intents[0]['source'] = chest['role']
    check_retained_owners(tmp_path, asdict(memory), allowed=name == 'wooden-chest')


@pytest.mark.parametrize('side', ['source', 'target'])
@pytest.mark.parametrize('role, unit, cell, allowed', [
    ('utility:boiler', 11, 100, False), ('utility:boiler', 11, 17, False),
    ('utility:boiler', 17, 200, False), ('utility:boiler', 100, 200, False),
    ('recipe:iron-plate', 11, 200, False), ('recipe:iron-plate', 17, 200, True),
    ('input:17:inserter', 11, 200, False), ('input:17:inserter', 100, 200, True),
    ('utility:boiler', 11, 11, False), ('utility:engine', 12, 200, False),
])
def test_connector_route_references(tmp_path, side, role, unit, cell, allowed):
    from jev_factorio.planning.connection_identity import connection_key
    from test_connector_checkpoint import fixture, reconcile

    owner, snapshot, native = fixture(unit=cell)
    reconcile(owner, snapshot, native, resume=True)
    routes = owner.connector_ownership['routes']
    _, route = routes.popitem()
    other = 'target' if side == 'source' else 'source'
    route[other], route[other + '_unit'] = 'utility:engine', 12
    route[side], route[side + '_unit'] = role, unit
    route['id'] = connection_key(route)
    routes[route['id']] = route
    memory = input_with_output()
    memory.session_id = snapshot.session_id
    memory.connector_ownership = owner.connector_ownership
    check_retained_owners(tmp_path, asdict(memory), allowed=allowed)


@pytest.mark.parametrize('change, allowed', [
    ('none', True), ('source_unit', False), ('source_role', False), ('endpoint_cell', False),
    ('cell_position', False), ('cell_kind', False), ('external_pipe', False),
])
def test_connectors_share_consistent_references(tmp_path, change, allowed):
    from jev_factorio.planning.connection_identity import connection_key
    from test_connector_checkpoint import RECEIPT, fixture, reconcile

    owner, snapshot, native = fixture()
    reconcile(owner, snapshot, native, resume=True)
    routes = owner.connector_ownership['routes']
    second = deepcopy(routes[RECEIPT])
    second.update(target='other:engine', target_unit=22)
    cell = second['cells'][0]
    if change == 'external_pipe':
        # Even an exact reference to another route's paid pipe is ineligible.
        second.update(paid=0, external=1, owned=False)
        cell.update(paid=False, external=True)
    else:
        cell['unit_number'] = 101
        if change not in ('cell_position', 'cell_kind'):
            cell['position']['x'] = 2.5
    if change == 'source_unit':
        second['source_unit'] = 21
    elif change == 'source_role':
        second['source'] = 'other:boiler'
    elif change == 'endpoint_cell':
        second['target_unit'] = 100
    elif change == 'cell_kind':
        second.update(kind='small-electric-pole', fluid='electricity')
    second['id'] = connection_key(second)
    routes[second['id']] = second
    memory = CampaignMemory(snapshot.session_id, 'rocket_launch',
                            connector_ownership=owner.connector_ownership)
    check_retained_owners(tmp_path, asdict(memory), allowed=allowed)


@pytest.mark.parametrize('owner', [None, 'input', 'output', 'successor', 'predecessor'])
@pytest.mark.parametrize('name', ['stone-furnace', 'steel-furnace'])
def test_fuel_target_furnace_type(tmp_path, owner, name):
    from test_cross_family_paid_identity import _solid_memory

    role, unit = 'recipe:iron-plate', 17
    value = asdict(_solid_memory())
    if owner in ('successor', 'predecessor'):
        successor = successor_checkpoint()
        value.update(successor)
        if owner == 'successor':
            role = GROWTH
        else:
            unit = value['successor_projects'][GROWTH]['predecessor_unit']
    elif owner == 'input':
        value.update(asdict(input_with_output()))
    elif owner == 'output':
        value['output_commitments'] = _output_owner(source=role, source_unit=unit)

    _, route = value['solid_commitments'].popitem()
    route.update(route=f'solid:5001:{unit}:coal:fuel', item='coal')
    route['source'].update(role='fuel-chest', name='wooden-chest', inventory='chest', recipe='')
    route['target'].update(role=role, unit_number=unit, name=name, inventory='fuel', recipe='',
                           position={'x': 7, 'y': 0},
                           bounds={'left_top': {'x': 6, 'y': -1},
                                   'right_bottom': {'x': 8, 'y': 1}})
    for part, paid in route['parts'].items():
        paid.update(role=f"{route['route']}:{part}", receipt=f'fuel:{part}')
    value['solid_commitments'][route['route']] = route
    value['solid_intents'] = [dict(source='fuel-chest', target=role, item='coal', destination='fuel')]
    check_retained_owners(tmp_path, value, allowed=owner is None or name == 'stone-furnace')


@pytest.mark.parametrize('collision', [None, 'target', 'chest', 'drill'])
def test_coal_corridor_furnace_identity(tmp_path, collision):
    from coal_supply_fixtures import full
    from jev_factorio import coal_supply, solid_routes
    from test_cross_family_paid_identity import _coal_memory_with_shared_solid_endpoint

    memory, _ = _coal_memory_with_shared_solid_endpoint()
    state = full()
    memory.coal_commitments = {key: coal_supply.commitment(row)
                               for key, row in coal_supply.sources(state).items()}
    memory.solid_commitments = {key: solid_routes.commitment(row)
                                for key, row in solid_routes.routes(state).items()}
    bundle = memory.coal_commitments['alpha']
    unit = bundle['parts'][collision]['unit_number'] if collision in ('chest', 'drill') else 3000
    chest = bundle['target']['unit_number'] if collision == 'target' else 3100
    memory.output_commitments = _output_owner(source_unit=unit, unit_start=chest)
    check_retained_owners(tmp_path, asdict(memory), allowed=collision is None)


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
    complete_fixture(value)
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False)
    backend.advance(produce=True)
    loop._observe()
    assert loop.memory.capital_investment is None
    loop.memory.save(path)
    value = json.loads(path.read_bytes())
    complete_fixture(value)
    raw = save(path, value)
    unchanged(path, raw, value, allowed=True)


@pytest.mark.parametrize('status', ['active', 'paused', 'qualified'])
def test_successor_project_holds_and_qualified_receipts(tmp_path, status):
    value = successor_checkpoint()
    complete_fixture(value)
    value['successor_projects'][GROWTH]['status'] = status
    path = tmp_path / 'successor.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=status == 'qualified')


@pytest.mark.parametrize('input_layout, output_layout, allowed', [
    ('input:17:joint:belts:3', 'output:17:joint', True),
    ('input:999:joint:belts:3', 'output:17:joint', False),
    ('input:17:joint:belts:3', 'output:999:joint', False),
    ('input:17:1:belts:3', 'output:17', True),
    ('input:17:1:belts:3', 'output:17:1:0:4', True),
    ('input:999:1:belts:3', 'output:17:1:0:4', False),
    ('input:17:1:belts:3', 'output:999:1:0:4', False),
])
def test_successor_layouts_match_furnace(tmp_path, input_layout, output_layout, allowed):
    value = successor_checkpoint()
    receipt = value['successor_receipts'][GROWTH]
    receipt.update(input_layout=input_layout, output_layout=output_layout)
    # All copies of the input layout agree even when they claim another unit.
    for section in ('use', 'qualification'):
        receipt[section]['input_layout'] = input_layout
    check_retained_owners(tmp_path, value, allowed=allowed)


@pytest.mark.parametrize('family', ['input', 'output'])
@pytest.mark.parametrize('unit', [17, 999])
def test_ordinary_layout_matches_furnace(tmp_path, family, unit):
    memory = input_with_output()
    memory.output_commitments = _output_owner(source='recipe:iron-plate', source_unit=17)
    route = next(iter(getattr(memory, family + '_commitments').values()))
    kind, _, suffix = route['layout'].split(':', 2)
    route['layout'] = f'{kind}:{unit}:{suffix}'
    check_retained_owners(tmp_path, asdict(memory), allowed=unit == 17)


@pytest.mark.parametrize('copper_first', [True, False])
@pytest.mark.parametrize('second_start, first_completed, allowed', [
    (0, 300, False),
    (36299, 300, False),
    (36300, 300, True),
    (36300, 36301, False),
    (36301, 36301, True),
])
def test_successors_must_qualify_in_sequence(tmp_path, copper_first, second_start, first_completed, allowed):
    value = successor_checkpoint()
    projects, receipts = value['successor_projects'], value['successor_receipts']
    copper = 'growth:copper-plate'
    projects[copper] = dict(projects[GROWTH], anchor='cell-site:copper:8:0',
                            source_unit=27, predecessor_unit=501)
    receipt = receipts[copper] = deepcopy(receipts[GROWTH])
    receipt.update(input_layout='input:27:1:belts:3', output_layout='output:27')
    set_native_roles(receipt['input'], receipt['output'], 27)
    for side in ('input', 'output'):
        for part in receipt[side].values():
            part.update(receipt='copper:' + part['receipt'], unit_number=part['unit_number'] + 1000)
    receipt['use'].update(source_unit=27, input_layout=receipt['input_layout'], job_id='copper-job',
                          recipe='copper-cable', quantity=3, outputs={'copper-cable': 6})
    receipt['qualification'].update(source_unit=27, input_layout=receipt['input_layout'],
                                    use_job_id='copper-job')

    # The saved JSON sorts copper before iron, regardless of start time.
    first, second = (copper, GROWTH) if copper_first else (GROWTH, copper)
    receipts[first]['use']['completed_tick'] = first_completed
    projects[second]['started_tick'] += second_start
    projects[second]['deadline_tick'] += second_start
    receipts[second]['use']['completed_tick'] += second_start
    for field in ('first_tick', 'last_tick', 'last_progress_tick'):
        receipts[second]['qualification'][field] += second_start
    check_retained_owners(tmp_path, value, allowed=allowed)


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
    ('use', {'outputs': {'coal': 3}}),
    ('use', {'outputs': {'iron-gear-wheel': 4}}),
    ('use', {'outputs': {'iron-gear-wheel': 3, 'coal': 1}}),
    ('use', {'recipe': 'copper-cable', 'outputs': {'copper-cable': 3}}),
    ('use', {'completed_tick': 36360}),
    ('qualification', {'positive_samples': 3}),
    ('qualification', {'produced': 3}),
    ('qualification', {'positive_samples': 601, 'produced': 601}),
    ('qualification', {'max_observation_gap': 59}),
    ('qualification', {'last_progress_tick': 36299}),
    ('qualification', {'positive_samples': 600, 'produced': 600}),
    ('use', {'quantity': 2}),
    ('use', {'quantity': 7}),
    ('use', {'recipe': 'copper-cable', 'outputs': {'copper-cable': 6}}),
    ('use', {'quantity': 201, 'requested': 101, 'finished': 101, 'outputs': {'iron-gear-wheel': 101}}),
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
    value = successor_checkpoint()
    complete_fixture(value)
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


@pytest.mark.parametrize('state, evidence, allowed', [
    ('building', 'pending', False), ('fault', 'paid', False),
    ('complete', 'paid', True), ('complete', 'external', False), ('complete', 'missing', False),
])
def test_connector_completion(tmp_path, state, evidence, allowed):
    from test_connector_checkpoint import RECEIPT, fixture, reconcile

    memory, snapshot, native = fixture(paid=evidence != 'external')
    reconcile(memory, snapshot, native, resume=True)
    route = memory.connector_ownership['routes'][RECEIPT]
    route.update(state=state, owned=state == 'complete' and evidence == 'paid')
    if evidence in ('pending', 'missing'):
        route['paid'] = 0
        route['cells'][0]['paid'] = False
    if evidence == 'pending':
        route['pending'] = 1
        route['cells'][0]['unit_number'] = None
    value = asdict(CampaignMemory(snapshot.session_id, 'rocket_launch',
                                  connector_ownership=memory.connector_ownership))
    check_retained_owners(tmp_path, value, allowed=allowed)


@pytest.mark.parametrize('change', [
    'none', 'missing_donor', 'actor_unit', 'force_index', 'unpaid_pole', 'unit', 'position',
])
def test_shared_poles_need_direct_payment_for_each_cell(tmp_path, change):
    from jev_factorio.planning.connection_identity import connection_key
    from test_shared_paid_connectors import retained

    owner, _, step = retained()
    routes = owner.connector_ownership['routes']
    shared = routes[connection_key(step.parameters)]
    donor = next(route for route in routes.values() if route['target'] == 'utility:lab')
    if change == 'missing_donor':
        del routes[donor['id']]
    elif change in ('actor_unit', 'force_index'):
        donor[change] += 1
    elif change == 'unpaid_pole':
        # The first shared pole is still paid, but the second has only external references.
        donor['cells'][1].update(paid=False, external=True)
        donor.update(paid=donor['paid'] - 1, external=1, owned=False)
    elif change == 'unit':
        shared['cells'][1]['unit_number'] += 1000
    elif change == 'position':
        shared['cells'][1]['position']['x'] += 1000
    memory = CampaignMemory(owner.session_id, 'rocket_launch',
                            connector_ownership=owner.connector_ownership)
    check_retained_owners(tmp_path, asdict(memory), allowed=change == 'none')


@pytest.mark.parametrize('change', ['none', 'layout', 'unit', 'parts', 'missing'])
def test_growth_input_matches_project(tmp_path, change):
    value = successor_checkpoint()
    complete_fixture(value)
    receipt = value['successor_receipts'][GROWTH]
    route = {'layout': receipt['input_layout'], 'source_unit': 17, 'parts': dict(receipt['input'])}
    value['input_commitments'][GROWTH] = route
    if change == 'layout':
        route['layout'] = 'input:17:2:belts:3'
    elif change == 'unit':
        route['source_unit'] = 999999
    elif change == 'parts':
        next_belt = f"belt:{len(route['parts']) - 1}"
        route['parts'][next_belt] = dict(
            role=f'input:17:{next_belt}', unit_number=999999, receipt='extra', paid=1)
    elif change == 'missing':
        value['successor_projects'].clear()
        value['successor_receipts'].clear()
    path = tmp_path / 'growth.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=change == 'none')


@pytest.mark.parametrize('progress, completed, allowed', [
    (36300, 36359, True), (34500, 36300, True), (34500, 36301, False),
])
def test_successor_cable_yield_and_sampling_limits(tmp_path, progress, completed, allowed):
    value = successor_checkpoint()
    complete_fixture(value)
    source = 'growth:copper-plate'
    for field in ('successor_projects', 'successor_receipts'):
        value[field][source] = value[field].pop(GROWTH)
    receipt = value['successor_receipts'][source]
    receipt['qualification']['last_progress_tick'] = progress
    receipt['use'].update(recipe='copper-cable', quantity=3, outputs={'copper-cable': 6},
                          completed_tick=completed)
    path = tmp_path / 'successor.json'
    unchanged(path, save(path, value), value, allowed=allowed)


@pytest.mark.parametrize('gap, allowed', [(1799, False), (1800, True), (1740, True)])
def test_maximum_gap_must_fit_one_progress_interval(tmp_path, gap, allowed):
    value = successor_checkpoint()
    complete_fixture(value)
    proof = value['successor_receipts'][GROWTH]['qualification']
    proof.update(positive_samples=20, max_observation_gap=gap)
    path = tmp_path / 'successor.json'
    unchanged(path, save(path, value), value, allowed=allowed)


def test_maximum_gap_can_occur_only_in_the_tail(tmp_path):
    value = successor_checkpoint()
    complete_fixture(value)
    receipt = value['successor_receipts'][GROWTH]
    receipt['use']['completed_tick'] = 38099
    receipt['qualification'].update(positive_samples=600, produced=600,
                                    max_observation_gap=1799, last_tick=38099)
    path = tmp_path / 'successor.json'
    unchanged(path, save(path, value), value, allowed=True)


def connector_owner():
    from test_connector_checkpoint import fixture, reconcile

    owner, snapshot, native = fixture()
    reconcile(owner, snapshot, native, resume=True)
    return owner.connector_ownership


@pytest.mark.parametrize('field', ['actor_unit', 'surface_index', 'force_index', None])
def test_independent_connectors_share_actor_and_world(tmp_path, field):
    from jev_factorio.planning.connection_identity import connection_key

    owner = connector_owner()
    routes = owner['routes']
    second = deepcopy(next(iter(routes.values())))
    second.update(target='other:engine', target_unit=22)
    second['cells'][0].update(unit_number=101, position={'x': 2.5, 'y': 1.5})
    if field:
        second[field] += 1
    second['id'] = connection_key(second)
    routes[second['id']] = second
    memory = CampaignMemory('test-session', 'rocket_launch', connector_ownership=owner)
    check_retained_owners(tmp_path, asdict(memory), allowed=field is None)


@pytest.mark.parametrize('field', ['surface_index', 'force_index', None])
def test_connector_matches_solid_epoch(tmp_path, field):
    from test_cross_family_paid_identity import _solid_memory

    memory = _solid_memory()
    owner = connector_owner()
    owner['session_id'] = memory.session_id
    route = next(iter(owner['routes'].values()))
    route['session_id'] = memory.session_id
    route['cells'][0]['position'] = {'x': .5, 'y': 2.5}
    if field:
        route[field] += 1
    memory.connector_ownership = owner
    check_retained_owners(tmp_path, asdict(memory), allowed=field is None)


@pytest.mark.parametrize('side', ['source', 'target'])
def test_connector_avoids_solid_endpoint_footprint(tmp_path, side):
    from test_cross_family_paid_identity import _solid_memory

    memory = _solid_memory()
    endpoint = next(iter(memory.solid_commitments.values()))[side]
    owner = connector_owner()
    owner['session_id'] = memory.session_id
    route = next(iter(owner['routes'].values()))
    route['session_id'] = memory.session_id
    point = endpoint['position']
    route['cells'][0]['position'] = {'x': point['x'], 'y': point['y'] + 1}
    memory.connector_ownership = owner
    check_retained_owners(tmp_path, asdict(memory), allowed=False)


@pytest.mark.parametrize('peer', ['connector', 'solid', 'outpost'])
@pytest.mark.parametrize('field', ['surface_index', 'force_index', None])
def test_outpost_matches_retained_world(tmp_path, peer, field):
    from test_cross_family_paid_identity import _outpost_memory, _solid_memory

    value = asdict(_outpost_memory())
    outposts = value['outpost_commitments']
    saved = next(iter(outposts.values()))
    if peer == 'connector':
        owner = connector_owner()
        owner['session_id'] = value['session_id']
        route = next(iter(owner['routes'].values()))
        route['session_id'] = value['session_id']
        route['cells'][0]['position'] = {'x': 999.5, 'y': 999.5}
        value['connector_ownership'] = owner
    elif peer == 'solid':
        solid = asdict(_solid_memory())
        value.update({key: row for key, row in solid.items() if key.startswith('solid_')})
    else:
        second = deepcopy(saved)
        for step in second['steps']:
            step['position']['x'] += 20
        for part in second['parts'].values():
            part['role'] = part['role'].replace('iron-ore', 'copper-ore')
            part['unit_number'] += 10
            part['receipt'] += ':copper'
        outposts['copper-ore'] = second
    if field:
        saved[field] += 1
    check_retained_owners(tmp_path, value, allowed=field is None)


@pytest.mark.parametrize('shift', [0, 1, 20])
@pytest.mark.parametrize('with_connector', [False, True])
def test_distinct_paid_outposts_do_not_overlap(tmp_path, shift, with_connector):
    from test_cross_family_paid_identity import _outpost_memory

    value = asdict(_outpost_memory())
    second = deepcopy(value['outpost_commitments']['iron-ore'])
    for step in second['steps']:
        step['position']['x'] += shift
    for part in second['parts'].values():
        part['role'] = part['role'].replace('iron-ore', 'copper-ore')
        part['unit_number'] += 10
        part['receipt'] += ':copper'
    value['outpost_commitments']['copper-ore'] = second
    if with_connector:
        owner = connector_owner()
        owner['session_id'] = value['session_id']
        route = next(iter(owner['routes'].values()))
        route['session_id'] = value['session_id']
        route['cells'][0]['position'] = {'x': 999.5, 'y': 999.5}
        value['connector_ownership'] = owner
    check_retained_owners(tmp_path, value, allowed=shift == 20)


@pytest.mark.parametrize('aligned', [False, True])
def test_solid_endpoint_matches_paid_outpost_position(tmp_path, aligned):
    from test_cross_family_paid_identity import _outpost_memory, _solid_memory

    value = asdict(_outpost_memory())
    outpost = value['outpost_commitments']['iron-ore']
    solid = asdict(_solid_memory())
    value.update({key: row for key, row in solid.items() if key.startswith('solid_')})
    source = next(iter(value['solid_commitments'].values()))['source']
    chest = outpost['parts']['chest']
    chest['unit_number'] = source['unit_number']
    source.update(role=chest['role'], name='wooden-chest', inventory='chest', recipe='',
                  position={'x': 1.5, 'y': .5},
                  bounds={'left_top': {'x': 1, 'y': 0}, 'right_bottom': {'x': 2, 'y': 1}})
    value['solid_intents'][0]['source'] = chest['role']
    if aligned:
        for step in outpost['steps']:
            step['position']['x'] -= 148
            step['position']['y'] += 2
    check_retained_owners(tmp_path, value, allowed=aligned)


@pytest.mark.parametrize('dx, dy, left, allowed', [
    (-149, 2, -.9, False),  # Chest at the source assembler.
    (-142, 2, -.9, False),  # Chest at the target assembler.
    (-151, 0, -.9, False),  # Drill footprint crosses the source with its center outside.
    (-152, 0, -.9, True),
    (-152, 0, -1, True),  # Drill touches the edge.
    (-152, 0, -1.25, False),  # Drill tile overlaps even though its center is outside.
])
def test_paid_outpost_avoids_solid_endpoints(tmp_path, dx, dy, left, allowed):
    from test_cross_family_paid_identity import _outpost_memory, _solid_memory

    value = asdict(_outpost_memory())
    solid = asdict(_solid_memory())
    value.update({key: row for key, row in solid.items() if key.startswith('solid_')})
    source = next(iter(value['solid_commitments'].values()))['source']
    source['bounds']['left_top']['x'] = left
    for step in value['outpost_commitments']['iron-ore']['steps']:
        step['position']['x'] += dx
        step['position']['y'] += dy
    check_retained_owners(tmp_path, value, allowed=allowed)


@pytest.mark.parametrize('dy, allowed', [(2, False), (3, True)])
def test_distinct_solid_endpoint_bounds_do_not_overlap(tmp_path, dy, allowed):
    from test_cross_family_paid_identity import _solid_memory

    memory = _solid_memory()
    first = next(iter(memory.solid_commitments.values()))
    second = deepcopy(first)
    for side in ('source', 'target'):
        endpoint = second[side]
        endpoint['role'] += ':second'
        endpoint['unit_number'] += 10
        endpoint['position']['y'] += dy
        for corner in endpoint['bounds'].values():
            corner['y'] += dy
    for step in second['steps']:
        step['position']['y'] += dy
    second.update(route='solid:5011:5012:iron-gear-wheel:input', layout='solid-layout:2')
    for key, part in second['parts'].items():
        part.update(role=f"{second['route']}:{key}", unit_number=part['unit_number'] + 10,
                    receipt=part['receipt'] + ':second')
    memory.solid_commitments[second['route']] = second
    memory.solid_intents.append(dict(memory.solid_intents[0], source=second['source']['role'],
                                     target=second['target']['role']))
    check_retained_owners(tmp_path, asdict(memory), allowed=allowed)


@pytest.mark.parametrize('actor', [11, 12, 100, 13])
def test_character_unit_is_distinct_from_endpoints_and_cells(tmp_path, actor):
    owner = connector_owner()
    next(iter(owner['routes'].values()))['actor_unit'] = actor
    memory = CampaignMemory('test-session', 'rocket_launch', connector_ownership=owner)
    check_retained_owners(tmp_path, asdict(memory), allowed=actor == 13)


@pytest.mark.parametrize('family, part', [('solid', 'belt:1'), ('outpost', 'chest'),
                                          ('outpost', 'drill'), ('coal', 'chest'), ('coal', 'drill')])
@pytest.mark.parametrize('overlap', [False, True])
def test_connector_avoids_paid_construction(tmp_path, family, part, overlap):
    from test_cross_family_paid_identity import (_solid_memory, _outpost_memory,
                                                 _coal_memory_with_shared_solid_endpoint)
    if family == 'coal':
        from coal_supply_fixtures import full
        from jev_factorio import coal_supply, solid_routes
        memory, _ = _coal_memory_with_shared_solid_endpoint()
        state = full()
        memory.coal_commitments = {key: coal_supply.commitment(row)
                                   for key, row in coal_supply.sources(state).items()}
        memory.solid_commitments = {key: solid_routes.commitment(row)
                                    for key, row in solid_routes.routes(state).items()}
    else:
        memory = _solid_memory() if family == 'solid' else _outpost_memory()
    saved = next(iter(getattr(memory, family + '_commitments').values()))
    step = next(step for step in saved['steps'] if step['part'] == part)
    owner = connector_owner()
    owner['session_id'] = memory.session_id
    route = next(iter(owner['routes'].values()))
    route['session_id'] = memory.session_id
    route['cells'][0]['unit_number'] = 999999
    point = step['position']
    route['cells'][0]['position'] = ({'x': point['x'] + (.5 if family == 'outpost' and part == 'drill' else 0),
                                      'y': point['y'] + (.5 if family == 'outpost' and part == 'drill' else 0)}
                                     if overlap else {'x': 999.5, 'y': 999.5})
    memory.connector_ownership = owner
    check_retained_owners(tmp_path, asdict(memory), allowed=not overlap)


@pytest.mark.parametrize('actor', [100, 17, 999999])
def test_character_unit_is_distinct_from_other_retained_entities(tmp_path, actor):
    memory = input_with_output()
    owner = connector_owner()
    owner['session_id'] = memory.session_id
    route = next(iter(owner['routes'].values()))
    route.update(session_id=memory.session_id, actor_unit=actor)
    route['cells'][0]['unit_number'] = 200
    memory.connector_ownership = owner
    check_retained_owners(tmp_path, asdict(memory), allowed=actor == 999999)

@pytest.mark.parametrize('identity', ['furnace', 'input', 'output', 'endpoint', 'distinct'])
def test_observed_actor_distinct_without_connectors(tmp_path, identity):
    from test_cross_family_paid_identity import _solid_memory

    value = asdict(input_with_output())
    solid = asdict(_solid_memory())
    for route in solid['solid_commitments'].values():
        for part in route['parts'].values():
            part['receipt'] += ':solid'
    value.update({key: row for key, row in solid.items() if key.startswith('solid_')})
    complete_fixture(value)
    observation = geometry_observation(value)
    input_owner = value['input_commitments'][SOURCE]
    output_owner = value['output_commitments'][SOURCE]
    endpoint = next(iter(value['solid_commitments'].values()))['source']
    units = {'furnace': input_owner['source_unit'],
             'input': input_owner['parts']['drill']['unit_number'],
             'output': output_owner['parts']['chest']['unit_number'],
             'endpoint': endpoint['unit_number'], 'distinct': 999999}
    observation.factory['acceptance_runtime']['actor_unit'] = units[identity]
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=identity == 'distinct', input_observation=observation)


@pytest.mark.parametrize('family,part', [
    ('ordinary_input', 'belt:2'), ('ordinary_input', 'drill'),
    ('ordinary_output', 'chest'), ('ordinary_output', 'inserter'),
    ('successor_input', 'belt:2'), ('successor_input', 'drill'),
    ('successor_output', 'chest'), ('successor_output', 'inserter'),
])
def test_connector_avoids_observed_input_and_output_footprints(tmp_path, family, part):
    if family.startswith('successor'):
        value = successor_checkpoint()
        source = GROWTH
        paid = value['successor_receipts'][source][family.removeprefix('successor_')][part]
    else:
        value = asdict(input_with_output())
        source = SOURCE
        paid = value[family.removeprefix('ordinary_') + '_commitments'][source]['parts'][part]
    from jev_factorio.connector_checkpoint import connection_key
    owner = connector_owner()
    owner['session_id'] = value['session_id']
    rows = list(owner['routes'].values())
    owner['routes'] = {}
    for row in rows:
        row['session_id'] = value['session_id']
        for cell in row['cells']:
            cell['unit_number'] += 100000
        row['id'] = connection_key(row)
        owner['routes'][row['id']] = row
    value['connector_ownership'] = owner
    complete_fixture(value)
    observation = geometry_observation(value)
    path = tmp_path / 'geometry.json'
    raw = save(path, value)
    unchanged(path, raw, value, allowed=True, input_observation=observation)
    unchanged(path, raw, value, allowed=False, input_observation=None)
    for alteration in ('identity', 'session', 'world'):
        invalid = deepcopy(observation)
        if alteration == 'identity':
            invalid.factory['entities'][paid['role']]['unit_number'] += 99999
        elif alteration == 'session':
            invalid.session_id = 'different'
        else:
            invalid.factory['acceptance_runtime']['surface_index'] += 1
        unchanged(path, raw, value, allowed=False, input_observation=invalid)
    route = next(iter(value['connector_ownership']['routes'].values()))
    point = observation.factory['entities'][paid['role']]['position']
    route['cells'][0]['position'] = ({'x': point['x'] + .5, 'y': point['y'] + .5}
                                     if part == 'drill' else dict(point))
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=False, input_observation=observation)


@pytest.mark.parametrize('successor', [False, True])
@pytest.mark.parametrize('dx,dy,allowed', [(-.5, -.5, False), (.5, -.5, False),
                                          (-.5, .5, False), (.5, .5, False),
                                          (1.5, .5, True)])
def test_connector_avoids_observed_furnace(tmp_path, successor, dx, dy, allowed):
    value = successor_checkpoint() if successor else asdict(input_with_output())
    source = GROWTH if successor else SOURCE
    owner = connector_owner()
    owner['session_id'] = value['session_id']
    route = next(iter(owner['routes'].values()))
    route['session_id'] = value['session_id']
    route['cells'][0]['unit_number'] = 999999
    value['connector_ownership'] = owner
    complete_fixture(value)
    observation = geometry_observation(value)
    furnace = observation.factory['entities'][source]['position']
    route['cells'][0]['position'] = {'x': furnace['x'] + dx, 'y': furnace['y'] + dy}
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=allowed, input_observation=observation)


@pytest.mark.parametrize('position', [None, {}, {'x': float('nan'), 'y': 0},
                                      {'x': .5, 'y': 0}, {'x': 1000001, 'y': 0}])
def test_observed_furnace_requires_valid_position(tmp_path, position):
    value = asdict(input_with_output())
    complete_fixture(value)
    observation = geometry_observation(value)
    observation.factory['entities'][SOURCE]['position'] = position
    path = tmp_path / 'checkpoint.json'
    unchanged(path, save(path, value), value, allowed=False, input_observation=observation)


@pytest.mark.parametrize('displaced', [False, True])
def test_solid_endpoint_matches_observed_furnace_position(tmp_path, displaced):
    from test_cross_family_paid_identity import _solid_memory

    value = asdict(input_with_output())
    solid = asdict(_solid_memory())
    value.update({key: row for key, row in solid.items() if key.startswith('solid_')})
    old_id, route = next(iter(value['solid_commitments'].items()))
    furnace_unit = value['input_commitments'][SOURCE]['source_unit']
    target = route['target']
    target.update(role=SOURCE, unit_number=furnace_unit, name='stone-furnace', inventory='fuel',
                  recipe='', position={'x': 7, 'y': 0},
                  bounds={'left_top': {'x': 6, 'y': -1},
                          'right_bottom': {'x': 8, 'y': 1}})
    route['item'] = 'coal'
    new_id = f"solid:{route['source']['unit_number']}:{furnace_unit}:{route['item']}:fuel"
    route['route'] = new_id
    for key, part in route['parts'].items():
        part['role'] = f'{new_id}:{key}'
        part['receipt'] += ':solid'
    value['solid_commitments'][new_id] = value['solid_commitments'].pop(old_id)
    value['solid_intents'][0].update(target=SOURCE, destination='fuel', item='coal')
    complete_fixture(value)
    observation = geometry_observation(value)
    if displaced:
        observation.factory['entities'][SOURCE]['position']['x'] += 10
    path = tmp_path / 'checkpoint.json'
    raw = save(path, value)
    load_checkpoint_bytes(raw, value['session_id'], value['target'], checkpoint_path=path)
    unchanged(path, raw, value, allowed=not displaced, input_observation=observation)
