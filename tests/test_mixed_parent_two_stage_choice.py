"""Offline regression for a mixed frontier across both decision stages."""
from copy import deepcopy
import json

import pytest

from jev_factorio import two_stage_decision as protocol
from jev_factorio.jev_client import MockJevClient
from jev_factorio.judgments import DEFAULT_MAX_REQUEST_BYTES, question_batch
from test_shared_parent_comparison import frontier


FLOOR = 0.45


def prepare_frontier(stale=False):
    plans, _, state = frontier()
    if stale:
        state['facts']['tick'] += 1
    original = deepcopy(state)
    context, questions, offered = question_batch(
        state, plans, max_bytes=DEFAULT_MAX_REQUEST_BYTES)
    assert state == original
    assert offered == plans
    binding = {
        'session_id': state['facts']['session_id'], 'target': 'rocket_launch',
        'source_revision': {'commit': 'a' * 40, 'source_sha256': 'b' * 64},
        'input_sha256': '1' * 64, 'state_sha256': '2' * 64,
        'frontier_sha256': '3' * 64, 'native_sha256': '4' * 64,
        'confidence_floor': FLOOR, 'max_request_bytes': DEFAULT_MAX_REQUEST_BYTES,
    }
    record = protocol.prepare(binding=binding, context=context, questions=questions,
                              offered=offered, input_candidate_ids=[p.id for p in plans])
    return plans, original, context, json.loads(json.dumps(record))


class SyntheticClient(MockJevClient):
    def __init__(self, chosen):
        self.chosen = chosen
        self.calls = []

    def evaluate(self, state, questions):
        self.calls.append((deepcopy(state), deepcopy(questions)))
        answers = super().evaluate(state, questions)
        if 'candidate' in questions:
            answers['candidate'].update(
                choice=self.chosen, confidence=0.24,
                probabilities={key: float(key == self.chosen)
                               for key in questions['candidate']['criteria']})
        return answers


def run_choice(record, chosen):
    client = SyntheticClient(chosen)
    saved = []
    decision = protocol.advance(
        record, client, commit=lambda row: saved.append(deepcopy(row)),
        fresh_native_digest=lambda: record['binding']['native_sha256'])
    assert len(client.calls) == 2
    ready = next(row for row in saved if row['phase'] == 'choice_ready')
    ready = json.loads(json.dumps(ready))
    protocol.validate(ready, record['binding']['session_id'], 'rocket_launch')
    rebuilt = protocol.choice_request(ready)
    assert rebuilt == ready['choice_request']
    assert rebuilt == {'state': client.calls[1][0], 'questions': client.calls[1][1]}
    assert len(json.dumps(rebuilt, ensure_ascii=False).encode()) <= DEFAULT_MAX_REQUEST_BYTES
    assert decision.plan_id is None
    assert decision.reason == 'low choice confidence'
    assert decision.diagnostics['candidate_rejections'] == {}
    assert saved[-1]['outcome'] == 'low_choice_confidence'
    return rebuilt


@pytest.mark.parametrize('chosen_index', [0, 1])
def test_qualified_mixed_frontier_survives_two_stage_choice(chosen_index):
    plans, original, context, record = prepare_frontier()
    assert context['shared_parent_comparison']['basis'] == (
        'current_owned_route_and_independently_qualified_recipe_branches')
    request = run_choice(record, plans[chosen_index].id)
    state = request['state']
    kit, pickup = (plan.id for plan in plans)
    proof = state['shared_parent_comparison']
    assert state['local_objective']['kind'] == 'qualified_shared_parent_branches'
    assert state['local_objective']['primary_target'] == proof['parent_target'] == {
        'item': 'automation-science-pack', 'inventory_target': 20,
        'ultimate_goal': 'rocket_launch'}
    assert proof['observed_tick'] == original['facts']['tick']
    assert proof['session_id'] == original['facts']['session_id']
    assert proof['kit_branch']['plan_id'] == kit
    assert proof['direct_parent_branch']['plan_id'] == pickup
    assert proof['kit_branch']['physical_route_bill']['transport-belt'] == 5
    assert proof['kit_branch']['belt_reserve_for_twenty_logistic_science'] == 20
    assert proof['preference_or_execution_authorized'] is False
    rows = state['candidate_evidence']
    assert rows[kit]['local_target']['item'] == 'transport-belt'
    assert rows[kit]['local_target']['inventory_target'] == 25
    assert rows[pickup]['local_target'] == proof['parent_target']
    transfer = rows[kit]['recipe_input_transfer_start_evidence']
    assert transfer['direct_native_recipe'] == 'iron-plate'
    assert transfer['ingredient'] == 'iron-ore'
    assert transfer['paid_quantity_to_transfer'] == 13
    assert transfer['recipe_dependency_chain']['local_target'] == rows[kit]['local_target']
    assert transfer['recipe_dependency_chain']['edges'][-1]['product'] == 'iron-plate'
    assert rows[pickup]['recipe_input_transfer_start_evidence'] is None
    assert 'recipe_dependency_chain' in rows[pickup]['bootstrap_output_pickup_start_evidence']
    assert set(request['questions']['candidate']['criteria']) == {kit, pickup, 'observe'}
    assert set(state['candidate_plans']) == {kit, pickup}
    assert all(state['validated_assessments'][key]['qualified'] for key in (kit, pickup))


def test_stale_parent_proof_does_not_produce_a_qualified_comparison():
    plans, original, context, record = prepare_frontier(stale=True)
    assert 'shared_parent_comparison' not in context
    assert context['local_objective'] == original['local_objective']
    request = run_choice(record, plans[0].id)
    assert 'shared_parent_comparison' not in request['state']
    assert request['state']['local_objective']['kind'] != 'qualified_shared_parent_branches'
    assert set(request['questions']['candidate']['criteria']) == {p.id for p in plans} | {'observe'}


@pytest.mark.parametrize('retained_index', [0, 1])
def test_choice_rebuilds_evidence_for_only_the_qualified_branch(retained_index):
    plans, _, _, record = prepare_frontier()
    retained, rejected = plans[retained_index].id, plans[1 - retained_index].id
    record['assessment'] = MockJevClient().evaluate(*protocol.assessment_request(record))
    record['assessment'][rejected + '/needs_observation']['noul'] = 0.8
    original = deepcopy(record)
    request = protocol.choice_request(record)
    assert record == original
    state = request['state']
    assert set(request['questions']['candidate']['criteria']) == {retained, 'observe'}
    assert set(state['candidate_evidence']) == set(state['candidate_plans']) == {retained}
    assert 'shared_parent_comparison' not in state
    assert 'shared_plan_materials' not in state
    assert state['local_objective']['kind'] != 'qualified_shared_parent_branches'
    assert state['local_objective']['primary_target'] == state['candidate_evidence'][retained]['local_target']


def test_rehashed_compact_request_still_requires_exact_reconstruction():
    _, _, _, record = prepare_frontier()
    prepared = record['prepared']
    prepared['context']['shared_parent_comparison']['observed_tick'] += 1
    record['prepared_sha256'] = protocol.digest({'binding': record['binding'], 'prepared': prepared})
    with pytest.raises(ValueError, match='complete candidate evidence'):
        protocol.validate(record, record['binding']['session_id'], 'rocket_launch')
