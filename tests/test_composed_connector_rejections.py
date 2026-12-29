"""Public checkpoint recovery controls for retained shared connector payments."""
from copy import deepcopy

import pytest

from jev_factorio.memory import load_checkpoint
from jev_factorio.planning.connection_identity import connection_key
from jev_factorio.skills import Plan
from test_composed_shared_connector import composed
from test_shared_paid_connectors import Pages


def restored(path, before):
    return load_checkpoint(path, before.session_id, before.target)


def evidence(memory, before):
    assert memory.pending == before.pending
    assert memory.attempt == before.attempt
    assert memory.connector_ownership == before.connector_ownership
    assert memory.reservations == before.reservations
    assert memory.attempt_outcomes == before.attempt_outcomes


def test_matching_checkpoint_finishes_original_once_and_persists(tmp_path):
    loop, before, _ = composed(tmp_path)
    loop.step()
    after = restored(tmp_path / 'controller.json', before)
    assert after.pending is None and after.attempt is None
    assert after.connector_ownership == before.connector_ownership
    assert not after.reservations
    new = [row for row in after.attempt_outcomes if row['id'] == before.attempt['id']]
    assert len(new) == 1 and new[0]['outcome'] == 'verified'
    assert len(after.attempt_outcomes) == len(before.attempt_outcomes) + 1


def test_wrong_network_reaches_composed_verification_and_retains_evidence(tmp_path, monkeypatch):
    loop, before, snapshot = composed(tmp_path)
    snapshot.factory['entities']['recipe:copper-cable']['electric_network_id'] = 999
    calls = []
    verify = loop._verify_pending
    def tracked(snapshot):
        calls.append(True)
        return verify(snapshot)
    monkeypatch.setattr(loop, '_verify_pending', tracked)
    loop.step()
    assert calls == [True]
    evidence(restored(tmp_path / 'controller.json', before), before)


@pytest.mark.parametrize('entity, field', [
    pytest.param('utility:engine', 'unit_number', id='source-unit'),
    pytest.param('recipe:copper-cable', 'unit_number', id='target-unit'),
    pytest.param('utility:lab', 'unit_number', id='donor-target-unit'),
    pytest.param(None, 'actor_unit', id='actor-unit'),
    pytest.param(None, 'surface_index', id='surface'),
    pytest.param(None, 'force_index', id='force'),
])
def test_changed_observed_connector_identity_retains_checkpoint(tmp_path, entity, field):
    loop, before, snapshot = composed(tmp_path)
    if entity is None:
        observation = snapshot.factory['acceptance_runtime']
    else:
        observation = snapshot.factory['entities'][entity]
    observation[field] += 1000

    # The same topology and retained pages still attest payment in isolation.
    step = Plan.from_dict(before.active_plan).steps[0]
    assert step.satisfied(snapshot)
    path = tmp_path / 'controller.json'
    # The composed fixture fails immediately on any gameplay or provider call.
    with pytest.raises(ValueError, match='(?i)connector'):
        loop.step()

    after = restored(path, before)
    assert after.status == 'uncertain'
    assert after.attempt['observation_error']['stage'] == 'observe'
    expected = deepcopy(before)
    expected.attempt['observation_error'] = after.attempt['observation_error']
    evidence(after, expected)


def test_changed_donor_page_rejected_before_credit(tmp_path):
    loop, before, _ = composed(tmp_path)
    donor = next(row for row in loop.backend._factory.routes.values() if row['target'] == 'utility:lab')
    donor['cells'][0]['unit_number'] += 999
    path = tmp_path / 'controller.json'
    with pytest.raises(ValueError, match='Paid connector unit changed'):
        loop.step()
    after = restored(path, before)
    assert after.attempt['observation_error']['stage'] == 'observe'
    expected = deepcopy(before)
    expected.attempt['observation_error'] = after.attempt['observation_error']
    evidence(after, expected)


def test_completed_route_active_receipt_is_rejected_on_public_resume(tmp_path):
    loop, before, snapshot = composed(tmp_path)
    receipt = next(iter(before.connector_ownership['routes']))
    # A completed route cannot be advertised as the route currently being built.
    snapshot.factory['connector_ownership']['active'] = receipt
    path = tmp_path / 'controller.json'

    with pytest.raises(ValueError, match='Invalid active connector route'):
        loop.step()

    after = restored(path, before)
    assert after.status == 'uncertain'
    assert after.attempt['observation_error']['stage'] == 'observe'
    expected = deepcopy(before)
    expected.attempt['observation_error'] = after.attempt['observation_error']
    evidence(after, expected)


def test_extension_route_evidence_rejected_through_public_composition(tmp_path):
    loop, before, snapshot = composed(tmp_path)
    # A composed extension cannot silently omit an already paid route receipt.
    receipt = next(iter(before.connector_ownership['routes']))
    del snapshot.factory['connector_ownership']['routes'][receipt]
    path = tmp_path / 'controller.json'

    with pytest.raises(ValueError, match='Native connector route disappeared'):
        loop.step()

    after = restored(path, before)
    assert after.status == 'uncertain'
    assert after.attempt['observation_error']['stage'] == 'observe'
    expected = deepcopy(before)
    expected.attempt['observation_error'] = after.attempt['observation_error']
    evidence(after, expected)


def test_missing_direct_anchor_reaches_composed_verification(tmp_path, monkeypatch):
    loop, before, _ = composed(tmp_path)
    step = Plan.from_dict(before.active_plan).steps[0]
    row = before.connector_ownership['routes'][connection_key(step.parameters)]
    external = next(cell for cell in row['cells'] if cell['external'])
    external['unit_number'] += 100000
    before.save(tmp_path / 'controller.json')
    loop.backend._factory = Pages(before.connector_ownership)
    calls = []
    verify = loop._verify_pending
    def tracked(snapshot):
        calls.append(True)
        return verify(snapshot)
    monkeypatch.setattr(loop, '_verify_pending', tracked)
    loop.step()
    assert calls == [True]
    evidence(restored(tmp_path / 'controller.json', before), before)


@pytest.mark.parametrize('conflict, message', [
    ('duplicate_paid', 'Paid connector unit reused'),
    ('attempt', 'Attempt does not match the pending operation'),
    ('background', 'Background'),
])
def test_invalid_checkpoint_is_rejected_without_side_effects(tmp_path, conflict, message):
    loop, before, _ = composed(tmp_path)
    if conflict == 'duplicate_paid':
        paid = [cell for row in before.connector_ownership['routes'].values()
                for cell in row['cells'] if cell['paid']]
        paid[1]['unit_number'] = paid[0]['unit_number']
    elif conflict == 'attempt':
        before.attempt['step_sha256'] = 'f' * 64
    else:
        before.background_job = {}
    path = tmp_path / 'controller.json'
    before.save(path)
    raw = path.read_bytes()
    with pytest.raises(ValueError, match=message):
        loop.step()
    assert path.read_bytes() == raw
    with pytest.raises(ValueError, match=message):
        restored(path, before)


def test_valid_background_obligation_holds_foreground_on_resume(tmp_path):
    loop, before, _ = composed(tmp_path)
    tick = before.last_tick
    before.background_schema = 1
    before.background_job = {
        'parameters': {'recipe': 'iron-gear-wheel', 'batches': 1, 'receipt': 'other-job'},
        'plan_id': 'other-plan', 'goal': before.active_goal, 'session_id': before.session_id,
        'actor': {'player_index': 1, 'unit_number': 2543, 'surface_index': 1, 'force_index': 1},
        'inputs': {'iron-plate': 2}, 'outputs': {'iron-gear-wheel': 1},
        'baseline': {'iron-gear-wheel': 0}, 'started_tick': tick,
        'last_progress_tick': tick, 'deadline_tick': tick + 1000, 'finished': 0, 'failed': '',
    }
    path = tmp_path / 'controller.json'
    before.save(path)
    assert restored(path, before).background_job == before.background_job
    loop.step()
    after = restored(path, before)
    evidence(after, before)
    assert after.background_job['parameters'] == before.background_job['parameters']
    assert after.background_job['failed']
    assert after.status == 'uncertain'
