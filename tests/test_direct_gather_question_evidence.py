"""Current direct-gather explanations must match their retained demand proof."""
from copy import deepcopy
from dataclasses import asdict
import json

import pytest

from jev_factorio import two_stage_decision as protocol
from jev_factorio.judgments import question_batch
from jev_factorio.memory import CampaignMemory
from jev_factorio.planning.decision_support import scheduling_context
from test_mining_outposts import MiningOutpostPlanner, RESOURCE, state_fixture
from test_outpost_objective_binding import frontier
from test_two_stage_decision import Client, SOURCE, run


HINT = 'binds this bounded gather to the current immediate parent target'


def check_packet(state, parent, gather, valid):
    packet, questions, _ = question_batch(state, [parent, gather], max_bytes=48000)
    local = packet['local_objective']
    if valid:
        assert (local.get('candidate_targets', {}).get(gather.id)
                or local.get('primary_target')) == gather.materials['local_objective']
    else:
        assert gather.id not in local.get('candidate_targets', {})
    for key in ('candidate', gather.id + '/useful_progress', gather.id + '/benefit'):
        assert (HINT in questions[key]['instructions']) == valid
    return packet, questions


def test_valid_pair_keeps_distinct_parent_request_and_compiled_quantity():
    _, _, state, parent, gather = frontier()
    packet, _ = check_packet(state, parent, gather, True)
    witness = packet['candidate_evidence'][gather.id]['direct_alternative_parent_demand_start_evidence']
    assert witness['parent_proposed_request_amount'] == 20
    assert witness['gather_quantity'] == 50


@pytest.mark.parametrize('mutation', [
    'parent_request', 'parent_step_resource', 'parent_step_layout', 'witness_resource',
    'witness_layout', 'witness_request_amount', 'witness_path', 'raw_path',
    'local_inventory', 'carried_inventory', 'gather_tick', 'parent_intent', 'synchronized_intent',
])
def test_changed_facts_remove_objective_and_explanation(mutation):
    _, _, state, parent, gather = frontier()
    row = state['candidate_evidence'][gather.id]
    proof = row['direct_alternative_parent_demand_start_evidence']
    if mutation == 'parent_request': parent.materials['proposed_outpost_request']['requested_amount'] += 1
    elif mutation == 'parent_step_resource': parent.steps[0].parameters['resource'] = 'iron-ore'
    elif mutation == 'parent_step_layout': parent.steps[0].parameters['layout'] = 'another-layout'
    elif mutation == 'witness_resource': proof['parent_outpost_resource'] = 'iron-ore'
    elif mutation == 'witness_layout': proof['parent_outpost_layout'] = 'another-layout'
    elif mutation == 'witness_request_amount': proof['parent_proposed_request_amount'] += 1
    elif mutation == 'witness_path': proof['current_direct_recipe_path'] = ['automation-science-pack', 'iron-plate', 'copper-ore']
    elif mutation == 'raw_path': row['raw_prerequisite']['planner_item_path'] = ['automation-science-pack', 'iron-plate', 'copper-ore']
    elif mutation == 'local_inventory': state['facts']['inventory']['automation-science-pack'] = 20
    elif mutation == 'carried_inventory': state['facts']['inventory']['copper-ore'] = 1
    elif mutation == 'gather_tick': gather.materials['work_intent']['observed_tick'] -= 1
    elif mutation == 'parent_intent': parent.materials['work_intent']['scope'] = 'lookahead'
    else:
        parent.materials['work_intent']['scope'] = 'lookahead'
        gather.materials['direct_alternative_to_proposed_outpost']['parent_purpose']['work_intent']['scope'] = 'lookahead'
    check_packet(state, parent, gather, False)


def test_assessed_parent_remains_evidence_only_and_explains_choice():
    snapshot, _, state, parent, gather = frontier()
    packet, questions = check_packet(state, parent, gather, True)
    binding = {'session_id': snapshot.session_id, 'target': 'rocket_launch',
               'source_revision': SOURCE, 'input_sha256': '1'*64, 'state_sha256': '2'*64,
               'frontier_sha256': '3'*64, 'native_sha256': protocol.native_digest(snapshot),
               'confidence_floor': .45, 'max_request_bytes': 48000}
    record = protocol.prepare(binding=binding, context=packet, questions=questions,
                              offered=[parent, gather], input_candidate_ids=[parent.id, gather.id])
    record['assessment'] = Client(reject=parent.id).evaluate(*protocol.assessment_request(record))
    record['phase'] = 'assessment_received'
    before = deepcopy(record)
    choice = protocol.choice_request(record)
    assert set(choice['state']['candidate_plans']) == {gather.id}
    assert parent.id not in choice['questions']['candidate']['criteria']
    serialized_parent = json.loads(json.dumps(parent.to_dict()))
    assert choice['state']['local_objective_parent_plans'] == {parent.id: serialized_parent}
    assert HINT in choice['questions']['candidate']['instructions']
    assert protocol.choice_request(json.loads(json.dumps(record))) == choice
    assert record == before


def test_scheduling_context_keeps_valid_direct_gather_target():
    _, _, state, _, gather = frontier()
    local = state['local_objective']
    assert (local.get('candidate_targets', {}).get(gather.id)
            or local['primary_target']) == gather.materials['local_objective']


@pytest.mark.parametrize('version', [2, 3, 4, 5])
@pytest.mark.parametrize('packs', [0, 20])
def test_stale_contract_only_keeps_historical_gather_hints(version, packs):
    _, _, state, parent, gather = frontier()
    contract = state['selection_contract']
    contract['candidate_objective_binding'] = version
    contract['observed_tick'] -= 1
    state['facts']['inventory']['automation-science-pack'] = packs
    packet, questions, _ = question_batch(state, [parent, gather], max_bytes=48000)
    if version == 5:
        local = packet['local_objective']
        assert local['primary_target'] is None
        assert gather.id not in local.get('candidate_targets', {})
    for key in ('candidate', gather.id + '/useful_progress', gather.id + '/benefit'):
        assert (HINT in questions[key]['instructions']) == (version < 5)


@pytest.mark.parametrize('mutation', [
    'plan_path', 'plan_tick', 'plan_ingredient', 'plan_product', 'plan_recipe',
    'row_recipe', 'intent_scope', 'row_scope',
])
@pytest.mark.parametrize('projection', ['questions', 'scheduling'])
def test_direct_parent_changes_clear_targets_in_questions_and_scheduling(mutation, projection, monkeypatch):
    from jev_factorio.planning import decision_support

    snapshot, loop, state, parent, gather = frontier()
    row = state['candidate_evidence'][gather.id]
    raw = gather.materials['raw_prerequisite']
    if mutation == 'plan_path': raw['planner_item_path'][1] = 'iron-plate'
    elif mutation == 'plan_tick': raw['observed_tick'] -= 1
    elif mutation == 'plan_ingredient': raw['ingredient'] = 'iron-ore'
    elif mutation == 'plan_product': raw['direct_product'] = 'iron-plate'
    elif mutation == 'plan_recipe': raw['recipe'] = 'iron-plate'
    elif mutation == 'row_recipe': row['raw_prerequisite']['direct_recipe'] = 'iron-plate'
    elif mutation == 'intent_scope': gather.materials['work_intent']['scope'] = 'immediate'
    else: row['work_scope'] = 'lookahead'

    if projection == 'questions':
        packet, _ = check_packet(state, parent, gather, False)
        assert packet['local_objective']['primary_target'] is None
        return

    monkeypatch.setattr(decision_support, 'candidate_evidence',
                        lambda *args: deepcopy(state['candidate_evidence']))
    scheduled = decision_support.scheduling_context(
        snapshot, loop.catalog, [parent, gather], 'rocket_launch')['local_objective']
    assert scheduled['primary_target'] is None
    assert gather.id not in scheduled.get('candidate_targets', {})


def test_settled_v4_drill_craft_and_gather_checkpoint_reloads():
    snapshot, catalog = state_fixture()
    snapshot.inventory = {'iron-plate': 5, 'coal': 5, 'wooden-chest': 1}
    planner = MiningOutpostPlanner(catalog, snapshot, 'rocket_launch')
    craft = planner._need(RESOURCE, 20)
    planner.plan = lambda: craft
    planner.focus = ('pipe', 41)
    plans = planner.candidates()
    gather = plans[1]
    assert craft.steps[0].parameters['recipe'] == 'burner-mining-drill'
    assert gather.steps[0].item == 'iron-ore'
    state = scheduling_context(snapshot, catalog, plans, 'rocket_launch')
    state.update(facts=snapshot.for_jev(), active_goal='rocket_launch',
                 decision_protocol=protocol.PROTOCOL)
    assert state['selection_contract']['candidate_objective_binding'] == 5
    assert gather.id not in state['local_objective']['candidate_targets']

    # Version four credited the gather by ordinary scope, even with a craft parent.
    state['selection_contract']['candidate_objective_binding'] = 4
    target = {'item': 'pipe', 'inventory_target': 41, 'ultimate_goal': 'rocket_launch'}
    state['local_objective']['candidate_targets'][gather.id] = target
    packet, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert packet['local_objective']['candidate_targets'][gather.id] == target
    binding = {'session_id': snapshot.session_id, 'target': 'rocket_launch',
               'source_revision': SOURCE, 'input_sha256': '1'*64, 'state_sha256': '2'*64,
               'frontier_sha256': '3'*64, 'native_sha256': protocol.native_digest(snapshot),
               'confidence_floor': .45, 'max_request_bytes': 48000}
    record = protocol.prepare(binding=binding, context=packet, questions=questions,
                              offered=offered, input_candidate_ids=[p.id for p in plans])
    _, rows = run(record, Client())
    settled = rows[-1]
    assert settled['phase'] == 'settled'
    choice = settled['choice_request']['state']
    assert choice['local_objective']['candidate_targets'][gather.id] == target
    memory = CampaignMemory(snapshot.session_id, 'rocket_launch', two_stage_decision=settled)
    raw = json.dumps(asdict(memory)).encode()
    loaded = CampaignMemory.from_bytes(raw, snapshot.session_id, 'rocket_launch')
    assert protocol.encoded(loaded.two_stage_decision) == protocol.encoded(settled)


@pytest.mark.parametrize('version', [4, 5])
def test_only_new_binding_requires_current_carried_inventory(version):
    _, _, state, parent, gather = frontier()
    state['selection_contract']['candidate_objective_binding'] = version
    state['facts']['inventory']['copper-ore'] = 1
    check_packet(state, parent, gather, version == 4)


def test_v4_choice_retains_assessed_parent_for_ordinary_scope_target():
    _, _, state, parent, gather = frontier()
    state['selection_contract']['candidate_objective_binding'] = 4
    gather.materials['work_intent']['scope'] = 'immediate'
    packet, _, offered = question_batch(
        state, [gather], max_bytes=48000, assessed_purpose_plans=[parent, gather])
    assert offered == [gather]
    assert packet['local_objective']['primary_target'] == gather.materials['local_objective']
    assert packet['local_objective_parent_plans'] == {parent.id: parent.to_dict()}
