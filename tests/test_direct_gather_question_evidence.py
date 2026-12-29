"""Current direct-gather explanations must match their retained demand proof."""
from copy import deepcopy
from dataclasses import asdict
from hashlib import sha256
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
PARENT_REASON = 'current_parent_local_target_raw_prerequisite'
WITNESS = 'direct_alternative_parent_demand_start_evidence'


def decision_record(snapshot, state, plans, *, input_ids=None):
    packet, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert offered == plans
    binding = {'session_id': snapshot.session_id, 'target': 'rocket_launch',
               'source_revision': SOURCE, 'input_sha256': '1'*64, 'state_sha256': '2'*64,
               'frontier_sha256': '3'*64, 'native_sha256': protocol.native_digest(snapshot),
               'confidence_floor': .45, 'max_request_bytes': 48000}
    return protocol.prepare(binding=binding, context=packet, questions=questions,
                            offered=offered,
                            input_candidate_ids=input_ids or [p.id for p in plans])


def check_unqualified_phases(snapshot, state, parent, gather):
    state['selection_contract']['candidate_objective_binding'] = 6
    before = deepcopy((state, [parent.to_dict(), gather.to_dict()]))
    record = decision_record(snapshot, state, [parent, gather])
    client = Client(reject=parent.id)
    _, rows = run(record, client)
    assert rows[-1]['phase'] == 'settled'
    assessment, choice = client.calls
    assert set(assessment[0]['candidate_plans']) == {parent.id, gather.id}
    assert set(choice[0]['candidate_plans']) == {gather.id}
    for packet, questions in (assessment, choice):
        row = packet['candidate_evidence'][gather.id]
        for key in (WITNESS, 'local_target', 'raw_prerequisite', 'current_raw_material_bill'):
            assert row.get(key) is None, key
        assert row['work_scope'] != 'immediate'
        assert PARENT_REASON not in row['reasons']
        assert (row.get('work_scope_provenance') or {}).get('qualified_current_scope') is None
        assert row['gather_start_evidence'] == before[0]['candidate_evidence'][gather.id]['gather_start_evidence']
        assert packet['candidate_plans'][gather.id]['steps'] == gather.to_dict()['steps']
        assert gather.id not in packet['local_objective'].get('candidate_targets', {})
        assert 'local_objective_parent_plans' not in packet
        assert all(HINT not in question['instructions'] for question in questions.values())
    assert (state, [parent.to_dict(), gather.to_dict()]) == before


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
    snapshot, loop, state, parent, gather = frontier()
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
    check_unqualified_phases(snapshot, state, parent, gather)
    assert loop.backend.calls == []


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
    assert choice['state']['local_objective_parent_plans'] == {parent.id: parent.to_dict()}
    assert HINT in choice['questions']['candidate']['instructions']
    assert record == before


def test_scheduling_context_keeps_valid_direct_gather_target():
    _, _, state, _, gather = frontier()
    local = state['local_objective']
    assert (local.get('candidate_targets', {}).get(gather.id)
            or local['primary_target']) == gather.materials['local_objective']


@pytest.mark.parametrize('version', [2, 3, 4, 5, 6])
@pytest.mark.parametrize('packs', [0, 20])
def test_stale_contract_only_keeps_historical_gather_hints(version, packs):
    _, _, state, parent, gather = frontier()
    contract = state['selection_contract']
    contract['candidate_objective_binding'] = version
    contract['observed_tick'] -= 1
    state['facts']['inventory']['automation-science-pack'] = packs
    packet, questions, _ = question_batch(state, [parent, gather], max_bytes=48000)
    if version >= 5:
        local = packet['local_objective']
        assert local['primary_target'] is None
        assert gather.id not in local.get('candidate_targets', {})
    for key in ('candidate', gather.id + '/useful_progress', gather.id + '/benefit'):
        assert (HINT in questions[key]['instructions']) == (version < 5)


def test_stale_current_contract_withholds_purpose_in_both_phases():
    snapshot, loop, state, parent, gather = frontier()
    state['selection_contract']['observed_tick'] -= 1
    check_unqualified_phases(snapshot, state, parent, gather)
    assert loop.backend.calls == []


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
    assert state['selection_contract']['candidate_objective_binding'] == 6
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


# V39 assessment and choice digests captured before version-six projection,
# using the request budget's order-sensitive serialization.
@pytest.mark.parametrize('version, paired, assessment_sha, choice_sha', [
    (None, True, '8453f5cf98e9ef1e1c02ad90e8faad7267112405d5c6d3d8985cc3d93f1e7320',
     '47b7963ddedb9515ebdc9e1ba9696431b87be635ca9d75b2c9360e405575e34c'),
    (1, True, '61e598387a208a67ae50aba1ba72d16805ee9c9f7b69a62453edaf46e63fce9b',
     'b8a5035c72734a749c3544c6eba7a657910662448aedc1ddc89bf1e1fe5a1509'),
    (2, True, '26e11999de38c8a22e00e712b74941aae25f381eb022fa211ec178d218e9a2d1',
     'ec6db5af3cedf04b225d9fe31a91eae422ee3f01e08d9d0eef0dac5df01cbfae'),
    (3, True, 'a008f37610f77ff20d96864ad1c27b835c04e53a749db7e252220c4865e6d462',
     'eb3e20595d59aedc08e0dc64ba3f5e8783ec9f1f811d7e7c2ce27c155715657f'),
    (4, True, 'a6a888d7adbdd44465f58d32ca3c9aed74363b2849f5c952fa8d46995564b9c6',
     'd1aba818b4030e12cf27a3a6e3ee13951e378b7272086f8fe639d08d5a359016'),
    (5, True, 'a245ab6d0b605f765420340734cc22bd2085fd772ca67ceb12bf1d656c02f28d',
     '8c861ec82a8398f0a673827b6512e74ea3a10c6c77546131ce366ebb07c4c39e'),
    (5, False, '932e7f54c7743cba68fddc2decc51432ebc120c68012a282edd628cef65b0b2b',
     '93374172ce2c4162de108adc2f4b7e50fc2985ef556700c9ffda9da2d37bda3c'),
])
def test_historical_v39_checkpoint_reconstructs_both_request_bytes(
        version, paired, assessment_sha, choice_sha):
    snapshot, loop, state, parent, gather = frontier()
    contract = state['selection_contract']
    if version is None:
        contract.pop('candidate_objective_binding')
    else:
        contract['candidate_objective_binding'] = version
    record = decision_record(snapshot, state, [parent, gather] if paired else [gather],
                             input_ids=[parent.id, gather.id])
    client = Client(reject=parent.id if paired else None)
    _, rows = run(record, client)
    settled = rows[-1]
    assert settled['phase'] == 'settled'
    memory = CampaignMemory(snapshot.session_id, 'rocket_launch', two_stage_decision=settled)
    raw = json.dumps(asdict(memory), allow_nan=False, separators=(',', ':')).encode()
    loaded = CampaignMemory.from_bytes(raw, snapshot.session_id, 'rocket_launch')

    def wire(packet):
        return json.dumps(packet, ensure_ascii=False, allow_nan=False).encode()

    assessed_state, assessed_questions = protocol.assessment_request(loaded.two_stage_decision)
    assessment = {'state': assessed_state, 'questions': assessed_questions}
    choice = protocol.choice_request(loaded.two_stage_decision)
    for (sent_state, sent_questions), reconstructed, expected in zip(
            client.calls, (assessment, choice), (assessment_sha, choice_sha), strict=True):
        assert wire(reconstructed) == wire({'state': sent_state, 'questions': sent_questions})
        assert sha256(wire(reconstructed)).hexdigest() == expected
    assert protocol.encoded(loaded.two_stage_decision) == protocol.encoded(settled)
    assert loop.backend.calls == []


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
