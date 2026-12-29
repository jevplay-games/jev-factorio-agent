"""Replay V39's native hold; synthetic assessments are not gameplay acceptance."""
from copy import deepcopy
import json

import pytest

from jev_factorio import two_stage_decision as protocol
from jev_factorio.judgments import question_batch
from test_buffer_component_demand import captured, context
from test_two_stage_decision import Client, SOURCE, run


PARENT_WITNESS = 'direct_alternative_parent_demand_start_evidence'
PARENT_REASON = 'current_parent_local_target_raw_prerequisite'


def frontier():
    snapshot, catalog, loop = captured('native-v39-outpost-objective.json')
    plans, state = context(snapshot, catalog, loop)
    parent = next(p for p in plans if p.steps[0].action == 'factory_outpost_build')
    gather = next(p for p in plans if p.steps[0].item == 'copper-ore')
    return snapshot, loop, state, parent, gather


def prepare(snapshot, packet, questions, offered, inputs, max_bytes):
    binding = {'session_id': snapshot.session_id, 'target': 'rocket_launch',
               'source_revision': SOURCE, 'input_sha256': '1'*64, 'state_sha256': '2'*64,
               'frontier_sha256': '3'*64, 'native_sha256': protocol.native_digest(snapshot),
               'confidence_floor': .45, 'max_request_bytes': max_bytes}
    return protocol.prepare(binding=binding, context=packet, questions=questions,
                            offered=offered, input_candidate_ids=[p.id for p in inputs])


def _assert_gather_start(packet, source, gather):
    row = packet['candidate_evidence'][gather.id]
    assert row['gather_start_evidence'] == source['gather_start_evidence']
    assert row['gather_start_evidence']['resource_in_current_observation'] is True
    assert row['gather_start_evidence']['fair_target_identity_observed'] is True
    assert packet['candidate_plans'][gather.id]['steps'] == gather.to_dict()['steps']


def test_captured_gather_retains_qualified_target_without_changing_scope_or_costs():
    snapshot, loop, state, parent, gather = frontier()
    before = deepcopy(state)
    plans = [parent, gather]
    before_plans = deepcopy([plan.to_dict() for plan in plans])
    packet, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert offered == plans
    record = prepare(snapshot, packet, questions, offered, plans, 48000)
    before_record = deepcopy(record)
    client = Client(reject=parent.id)
    result, _ = run(record, client)
    assert result.plan_id == gather.id
    (assessment, assessment_questions), (choice, choice_questions) = client.calls
    assert assessment['selection_contract']['candidate_objective_binding'] == 6
    assert set(assessment['candidate_plans']) == {parent.id, gather.id}
    assert 'local_objective_parent_plans' not in assessment
    assert set(choice['candidate_plans']) == {gather.id}
    assert set(choice_questions['candidate']['criteria']) == {gather.id, 'observe'}
    assert choice['local_objective_parent_plans'] == {parent.id: parent.to_dict()}
    assert choice['validated_assessments'][parent.id]['rejections'] == ['missing_start_evidence']
    source = before['candidate_evidence'][gather.id]
    assert source[PARENT_WITNESS]['parent_plan_id'] == parent.id
    assert source['current_raw_material_bill']['gather_resource'] == 'copper-ore'
    for phase in (assessment, choice):
        _assert_gather_start(phase, source, gather)
        row = phase['candidate_evidence'][gather.id]
        assert row[PARENT_WITNESS] == source[PARENT_WITNESS]
        assert row['current_raw_material_bill'] == source['current_raw_material_bill']
        assert row['work_scope'] == 'immediate'
        assert PARENT_REASON in row['reasons']
        assert phase['local_objective']['primary_target'] == gather.materials['local_objective']
    for question in (assessment_questions[gather.id + '/benefit'],
                     assessment_questions[gather.id + '/useful_progress'],
                     choice_questions['candidate']):
        assert PARENT_WITNESS in question['instructions']
    assert gather.materials['work_intent']['scope'] == 'lookahead'
    assert gather.steps[0].parameters == {'resource': 'copper-ore', 'quantity': 50}
    assert loop.backend.calls == [] and state == before
    assert [plan.to_dict() for plan in plans] == before_plans
    assert record == before_record


@pytest.mark.parametrize('version', [2, 3, 4])
def test_two_stage_choice_keeps_demand_parent_as_evidence_only(version):
    snapshot, _, state, parent, gather = frontier()
    state['selection_contract']['candidate_objective_binding'] = version
    packet, questions, offered = question_batch(state, [parent, gather], max_bytes=48000)
    record = prepare(snapshot, packet, questions, offered, offered, 48000)
    record['assessment'] = Client(reject=parent.id).evaluate(*protocol.assessment_request(record))
    record['phase'] = 'assessment_received'
    before = deepcopy(record)
    choice = protocol.choice_request(record)
    assert set(choice['state']['candidate_plans']) == {gather.id}
    assert parent.id not in choice['questions']['candidate']['criteria']
    if version == 4:
        assert choice['state']['local_objective']['primary_target'] == gather.materials['local_objective']
        assert choice['state']['local_objective_parent_plans'] == {parent.id: parent.to_dict()}
        assert 'evidence only' in choice['state']['execution_contract']
    else:
        assert choice['state']['local_objective']['candidate_targets'] == {}
        assert 'local_objective_parent_plans' not in choice['state']
    assert len(json.dumps(choice).encode()) <= 48000
    assert record == before
    protocol.validate(record, snapshot.session_id, 'rocket_launch')


@pytest.mark.parametrize('mutation', ['tick', 'session', 'quantity', 'target', 'proof',
                                     'parent_id', 'parent_target', 'parent_request'])
def test_bad_parent_evidence_cannot_supply_a_target(mutation):
    _, _, state, parent, gather = frontier()
    proof = state['candidate_evidence'][gather.id]['direct_alternative_parent_demand_start_evidence']
    if mutation == 'tick': proof['observed_tick'] -= 1
    elif mutation == 'session': proof['session_id'] = 'different'
    elif mutation == 'quantity': proof['gather_quantity'] = True
    elif mutation == 'target': proof['parent_local_target_item'] = 'iron-plate'
    elif mutation == 'proof': state['candidate_evidence'][gather.id]['direct_alternative_parent_demand_start_evidence'] = None
    elif mutation == 'parent_id': proof['parent_plan_id'] = 'different'
    elif mutation == 'parent_target': parent.materials['local_objective']['inventory_target'] += 1
    else: parent.materials['proposed_outpost_request']['requested_amount'] += 1
    packet, _, _ = question_batch(state, [parent, gather], max_bytes=48000)
    assert gather.id not in packet['local_objective']['candidate_targets']


@pytest.mark.parametrize('trim', ['subset', 'candidate_limit', 'byte_limit'])
def test_unassessed_parent_removed_from_packet_cannot_qualify_gather(trim):
    snapshot, loop, state, parent, gather = frontier()
    before = deepcopy(state)
    before_plans = deepcopy([parent.to_dict(), gather.to_dict()])
    options = {'max_bytes': 48000}
    plans = [gather] if trim == 'subset' else [gather, parent]
    if trim == 'candidate_limit': options['max_candidates'] = 1
    if trim == 'byte_limit':
        pair_state, pair_questions, pair = question_batch(state, plans, max_bytes=48000)
        assert pair == plans
        pair_bytes = json.dumps({'state': pair_state, 'questions': pair_questions},
                                ensure_ascii=False, allow_nan=False).encode('utf-8')
        options['max_bytes'] = len(pair_bytes) - 1
    packet, questions, offered = question_batch(state, plans, **options)
    assert offered == [gather]
    record = prepare(snapshot, packet, questions, offered, plans, options['max_bytes'])
    client = Client()
    run(record, client)
    (assessment, assessment_questions), (choice, choice_questions) = client.calls
    assert set(assessment['candidate_plans']) == {gather.id}
    assert list(choice['validated_assessments']) == [gather.id]
    assert set(choice['candidate_plans']) == {gather.id}
    assert set(choice_questions['candidate']['criteria']) == {gather.id, 'observe'}
    source = before['candidate_evidence'][gather.id]
    assert source[PARENT_WITNESS] is not None and source['current_raw_material_bill'] is not None
    for phase in (assessment, choice):
        assert phase['local_objective']['primary_target'] is None
        assert phase['local_objective']['candidate_targets'] == {}
        assert 'local_objective_parent_plans' not in phase
        assert parent.id not in phase['candidate_evidence']
        _assert_gather_start(phase, source, gather)
        row = phase['candidate_evidence'][gather.id]
        assert row.get(PARENT_WITNESS) is None
        assert row.get('local_target') is None
        assert row.get('raw_prerequisite') is None
        assert row.get('current_raw_material_bill') is None
        assert row['work_scope'] == 'lookahead'
        assert (row.get('work_scope_provenance') or {}).get('qualified_current_scope') is None
        assert PARENT_REASON not in row['reasons']
    for question in (assessment_questions[gather.id + '/benefit'],
                     assessment_questions[gather.id + '/useful_progress'],
                     choice_questions['candidate']):
        assert PARENT_WITNESS not in question['instructions']
    assert loop.backend.calls == [] and state == before
    assert [parent.to_dict(), gather.to_dict()] == before_plans
