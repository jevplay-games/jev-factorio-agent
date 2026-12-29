from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import pytest

from jev_factorio.skills import Plan
from jev_factorio.state import GameSnapshot
from jev_factorio.planning.catalog import Catalog
from jev_factorio.planning.decision_support import craft_demand, qualified_craft_demand
from jev_factorio.planning.bootstrap_chain import catalog_projection
from jev_factorio.planning.decision_support import scheduling_context
from jev_factorio.judgments import question_batch, select_plan


def case():
    data = json.loads((Path(__file__).parent/'fixtures/native-v18-craft-demand.json').read_text())
    snapshot = GameSnapshot(**deepcopy(data['facts']))
    catalog = Catalog.from_dict(data['catalog'])
    plans = [Plan.from_dict(p) for p in data['plans']]
    return snapshot, catalog, plans, data


def context(snapshot, catalog, plans):
    facts = snapshot.for_jev()
    facts['factory']['recipe_dependency_catalog'] = catalog_projection(snapshot, catalog, plans)
    return {'facts': facts, 'active_goal': 'rocket_launch', 'history': [],
            **scheduling_context(snapshot, catalog, plans, 'rocket_launch')}


def test_recorded_gear_hold_gets_native_recipe_quantities_without_overriding_rejection():
    snapshot, catalog, plans, data = case(); plan = plans[0]
    state = context(snapshot, catalog, plans)
    proof = state['candidate_evidence'][plan.id]['craft_recipe_demand']
    assert proof['required_product_inventory'] == proof['remaining_product_deficit'] == 20
    assert proof['carried_product'] == 0 and proof['carried_inputs'] == {'iron-plate': 40}
    assert proof['native_craft_recipe']['ingredients'][0]['amount'] == 2
    assert proof['recipe_dependency_chain']['edges'][0]['input_inventory_target'] == 20
    assert qualified_craft_demand(plan, state['facts'], state['candidate_evidence'][plan.id])
    packet, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert offered == plans
    assert 'craft_recipe_demand' in questions[plan.id+'/useful_progress']['instructions']
    assert len(json.dumps({'state': packet, 'questions': questions}).encode()) <= 48000
    class Recorded:
        def evaluate(self, *args): return deepcopy(data['recorded_answers'])
    decision = select_plan(Recorded(), state, plans)
    assert decision.plan_id is None and decision.reason == 'Candidate evidence insufficient'


@pytest.mark.parametrize('change', ['tick', 'session', 'catalog', 'recipe', 'recipe_bool',
    'inventory', 'satisfied', 'path', 'queue', 'actor', 'quantity', 'threshold', 'receipt',
    'scope', 'local', 'hand_category', 'proof', 'cost', 'protocol', 'foreground'])
def test_native_contradictions_remove_the_demand_witness(change):
    snapshot, catalog, plans, _ = case(); plan = plans[0]
    state = context(snapshot, catalog, plans); row = state['candidate_evidence'][plan.id]
    facts = state['facts']; observed = facts['factory']['recipe_dependency_catalog']
    if change == 'tick': observed['tick'] += 1
    elif change == 'session': facts['session_id'] = 'wrong'
    elif change == 'catalog': observed['version'] = 'wrong'
    elif change == 'recipe': observed['recipes']['automation-science-pack']['ingredients'][1]['amount'] = 2
    elif change == 'recipe_bool': observed['recipes']['iron-gear-wheel']['products'][0]['probability'] = True
    elif change == 'inventory': facts['inventory']['iron-plate'] = 39
    elif change == 'satisfied': facts['inventory']['automation-science-pack'] = 20
    elif change == 'path': plan.materials['craft_dependency']['planner_item_path'] = ['copper-plate','iron-gear-wheel']
    elif change == 'queue': facts['factory']['crafting_queue'] = 1
    elif change == 'actor': facts['factory']['player_connected'] = False
    elif change == 'quantity': plan.steps[0].parameters['batches'] = 21
    elif change == 'threshold': plan = replace(plan, steps=(replace(plan.steps[0], threshold=19),))
    elif change == 'receipt': plan.steps[0].parameters['receipt'] = 'different'
    elif change == 'scope': row['work_scope'] = 'lookahead'
    elif change == 'local': row['local_target']['inventory_target'] += 1
    elif change == 'hand_category': observed['hand_categories']['crafting'] = 1
    elif change == 'proof': row['craft_recipe_demand']['remaining_product_deficit'] = 21
    elif change == 'cost': plan.steps[0].costs['iron-plate'] = 39
    elif change == 'protocol': facts['factory']['craft_jobs_protocol'] = 0
    else: plan = replace(plan, steps=(replace(plan.steps[0], action='factory_craft', effect='inventory',
        parameters={k:v for k,v in plan.steps[0].parameters.items() if k != 'receipt'}),))
    assert not qualified_craft_demand(plan, facts, row)
    _, questions, _ = question_batch(state, [plan], max_bytes=48000)
    assert 'craft_recipe_demand' not in questions[plan.id+'/useful_progress']['instructions']


def assert_no_intermediate_guidance(state, plan):
    _, questions, offered = question_batch(state, [plan], max_bytes=48000)
    assert offered == [plan]
    assert 'craft_recipe_demand' not in questions[plan.id + '/useful_progress']['instructions']
    assert '`craft_dependency` links' not in questions[plan.id + '/useful_progress']['instructions']
    assert '`craft_dependency` traces' not in questions[plan.id + '/benefit']['instructions']
    assert 'The sole offered handcraft has current' not in questions['candidate']['instructions']


@pytest.mark.parametrize('change', [
    'inventory', 'bound', 'queue', 'untyped_queue', 'missing_actor', 'different_actor',
    'missing_catalog', 'recipe', 'expected_product', 'wrong_basis', 'wrong_tick',
    'malformed_contract', 'stale_contract', 'missing_dependency', 'missing_demand',
    'untyped_intent_tick',
])
def test_contrary_current_facts_never_fall_back_to_intermediate_guidance(change):
    snapshot, catalog, (plan,), _ = case()
    state = context(snapshot, catalog, [plan])
    facts = state['facts']
    factory = facts['factory']
    row = state['candidate_evidence'][plan.id]
    if change == 'inventory': facts['inventory']['iron-plate'] = 39
    elif change == 'bound': factory['player_bound'] = False
    elif change == 'queue': factory['crafting_queue'] = 1
    elif change == 'untyped_queue': factory['crafting_queue'] = False
    elif change == 'missing_actor': del factory['craft_job_actor']
    elif change == 'different_actor': factory['craft_job_actor']['unit_number'] += 1
    elif change == 'missing_catalog': del factory['recipe_dependency_catalog']
    elif change == 'recipe':
        factory['recipe_dependency_catalog']['recipes']['iron-gear-wheel']['ingredients'][0]['amount'] = 3
    elif change == 'expected_product':
        row['craft_start_evidence']['expected_products_after_native_verification']['iron-gear-wheel'] = 21
    elif change == 'wrong_basis': row['craft_dependency']['basis'] = 'proposal_only'
    elif change == 'wrong_tick': row['craft_dependency']['observed_tick'] = float(snapshot.tick)
    elif change == 'malformed_contract': state['selection_contract']['intermediate_craft_binding'] = True
    elif change == 'stale_contract': state['selection_contract']['observed_tick'] -= 1
    elif change == 'missing_dependency': del row['craft_dependency']
    elif change == 'missing_demand': del row['craft_recipe_demand']
    else: plan.materials['work_intent']['observed_tick'] = float(snapshot.tick)
    assert row['craft_start_evidence']['inputs_in_inventory_now'] is True
    assert row['craft_start_evidence']['player_connected_and_bound'] is True
    assert row['craft_start_evidence']['crafting_queue_empty'] is True
    assert_no_intermediate_guidance(state, plan)


@pytest.mark.parametrize('missing', ['marker', 'actor'])
def test_incomplete_binding_cannot_restore_legacy_hints(missing):
    snapshot, catalog, (plan,), _ = case()
    state = context(snapshot, catalog, [plan])
    if missing == 'marker':
        del state['selection_contract']['intermediate_craft_binding']
        state['facts']['factory']['crafting_queue'] = 1
    else:
        del state['candidate_evidence'][plan.id]['intermediate_craft_actor']
    assert_no_intermediate_guidance(state, plan)


@pytest.mark.parametrize('status,reuse,ready', [
    (None, False, True), ('completed', False, True), ('completed', True, False),
    ('invalid', False, False), ('running', False, False), ('preparing', False, False),
])
def test_previous_job_controls_native_admission_without_a_future_receipt(status, reuse, ready):
    snapshot, catalog, (plan,), _ = case()
    state = context(snapshot, catalog, [plan])
    factory = state['facts']['factory']
    if status is None:
        del factory['craft_job']
    else:
        factory['craft_job']['status'] = status
        if reuse:
            factory['craft_job']['id'] = plan.steps[0].parameters['receipt']
    snapshot.factory['craft_job'] = factory.get('craft_job')
    assert (craft_demand(snapshot, catalog, plan) is not None) is ready
    if not ready:
        assert_no_intermediate_guidance(state, plan)
    else:
        _, questions, _ = question_batch(state, [plan], max_bytes=48000)
        assert 'Prefer this bounded craft' in questions['candidate']['instructions']
        assert 'craft_recipe_demand' in questions[plan.id + '/useful_progress']['instructions']


def test_nonexistent_interior_hop_does_not_qualify_or_break_mixed_batch():
    snapshot, catalog, (plan,), _ = case()
    other = deepcopy(replace(plan, id=plan.id + ':invented-hop'))
    other.materials['craft_dependency']['planner_item_path'].insert(1, 'nonexistent-intermediate')
    facts = snapshot.for_jev()
    facts['factory']['recipe_dependency_catalog'] = catalog_projection(snapshot, catalog, [plan])
    plans = [plan, other]
    state = {'facts': facts, **scheduling_context(snapshot, catalog, plans, 'rocket_launch')}
    _, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert offered == plans
    assert 'craft_recipe_demand' in questions[plan.id+'/useful_progress']['instructions']
    assert '`craft_dependency` traces' in questions[plan.id+'/benefit']['instructions']
    assert_no_intermediate_guidance(state, other)
    assert 'craft_recipe_demand' not in questions[other.id+'/useful_progress']['instructions']
    assert '`craft_dependency` links' not in questions[other.id+'/useful_progress']['instructions']
    assert facts['factory']['recipe_dependency_catalog'] == catalog_projection(snapshot, catalog, plans)


def bind_native_actor(snapshot, catalog):
    snapshot.world_kind = 'fle'
    snapshot.game_version = catalog.version
    snapshot.factory.update(tick=snapshot.tick, craft_job_actor={
        'session_id': snapshot.session_id, 'player_index': 1, 'unit_number': 1,
        'surface_index': 1, 'force_index': 1,
    })


def projected_case(snapshot, catalog, plans):
    bind_native_actor(snapshot, catalog)
    return context(snapshot, catalog, plans)


@pytest.mark.parametrize('change', [None, 'actor', 'interior', 'queue', 'machine', 'missing_catalog'])
def test_native_machine_craft_uses_its_own_production_edge(change):
    from test_machine_construction_prerequisite import craft_case
    snapshot, catalog, plan = craft_case()
    state = projected_case(snapshot, catalog, [plan])
    factory = state['facts']['factory']
    observed = factory['recipe_dependency_catalog']
    if change == 'actor': factory['craft_job_actor']['unit_number'] += 1
    elif change == 'interior': observed['recipes']['iron-gear-wheel']['ingredients'] = []
    elif change == 'queue': factory['crafting_queue'] = 1
    elif change == 'machine': observed['machines']['stone-furnace']['categories'] = {}
    elif change == 'missing_catalog': del factory['recipe_dependency_catalog']
    _, questions, _ = question_batch(state, [plan], max_bytes=48000)
    for key in ('candidate', plan.id + '/useful_progress', plan.id + '/benefit'):
        assert ('`machine_construction_prerequisite`' in questions[key]['instructions']) is (change is None)
    assert ('Prefer this bounded craft' in questions['candidate']['instructions']) is (change is None)
    assert 'craft_recipe_demand' not in questions[plan.id + '/useful_progress']['instructions']


@pytest.mark.parametrize('change', [None, 'invented', 'stale_path', 'no_inputs'])
def test_immediate_overlap_requires_current_craft_demand(change):
    from test_craft_overlap_evidence import case as overlap_case
    snapshot, catalog, plans = overlap_case()
    craft, gather = plans
    path = craft.materials['craft_dependency']['planner_item_path']
    if change == 'invented': path.insert(1, 'unrelated')
    state = projected_case(snapshot, catalog, plans)
    key = 'independent_gather_overlap'
    assert (key in state['candidate_evidence'][craft.id]) is (change != 'invented')
    if change == 'no_inputs': state['facts']['inventory']['iron-plate'] = 0
    elif change == 'stale_path': path.insert(1, 'unrelated')
    before = deepcopy(state)
    packet, _, offered = question_batch(state, plans, max_bytes=48000)
    assert offered == [craft, gather] and state == before
    assert (key in packet['candidate_evidence'][craft.id]) is (change is None)


def furnace_overlap_case(world_kind):
    from jev_factorio.planning.ready_work import ReadyWorkPlanner
    from test_craft_overlap_evidence import case as overlap_case

    snapshot, catalog, _ = overlap_case()
    snapshot.inventory.update({'iron-plate': 0, 'iron-ore': 36, 'stone': 5})
    planner = ReadyWorkPlanner(catalog, snapshot, 'rocket_launch')
    planner.plan = lambda: planner._need('lab', 1)
    craft, gather = planner.candidates()
    step = craft.steps[0]
    assert step.item == 'stone-furnace' and gather.steps[0].item == 'copper-ore'
    craft = replace(craft, steps=(replace(step, action='factory_craft_job', effect='craft_job_complete',
        parameters={**step.parameters, 'receipt': 'furnace-overlap'}),))
    plans = [craft, gather]
    if world_kind == 'fle':
        state = projected_case(snapshot, catalog, plans)
    else:
        state = {'facts': snapshot.for_jev(), **scheduling_context(snapshot, catalog, plans, 'rocket_launch')}
    return snapshot, state, plans


@pytest.mark.parametrize('world_kind', ['fle', 'mock'])
@pytest.mark.parametrize('change', [
    None, 'partial_stock', 'satisfied', 'no_nearby', 'no_target', 'moved', 'surface', 'name',
    'plan_raw_tick', 'intent_tick', 'wrong_path', 'wrong_quantity', 'wrong_peer', 'wrong_id',
    'start_session', 'start_tick', 'raw_tick',
])
def test_furnace_comparison_rechecks_offered_gather_without_losing_craft(world_kind, change):
    from jev_factorio.planning.decision_support import add_craft_overlap_evidence

    snapshot, state, plans = furnace_overlap_case(world_kind)
    craft, gather = plans
    facts, rows = state['facts'], state['candidate_evidence']
    key = 'independent_gather_overlap'
    original = rows[craft.id][key]
    _, questions, _ = question_batch(state, plans, max_bytes=48000)
    useful = questions[craft.id + '/useful_progress']['instructions']
    assert '`machine_construction_prerequisite`' in useful
    step = gather.steps[0]
    sites = facts['factory']['fair_resource_targets']
    site = sites[step.item]
    peer = rows[gather.id]
    if change == 'partial_stock': facts['inventory'][step.item] = 1
    elif change == 'satisfied': facts['inventory'][step.item] = step.threshold
    elif change == 'no_nearby': del facts['nearby_resources'][step.item]
    elif change == 'no_target': del sites[step.item]
    elif change == 'moved': site['position'] = {'x': 0, 'y': site['position']['x']}
    elif change == 'surface': site['surface_index'] += 1
    elif change == 'name': site['name'] = 'iron-ore'
    elif change == 'plan_raw_tick': gather.materials['raw_prerequisite']['observed_tick'] -= 1
    elif change == 'intent_tick': gather.materials['work_intent']['observed_tick'] -= 1
    elif change == 'wrong_path': gather.materials['raw_prerequisite']['planner_item_path'][1] = 'other'
    elif change == 'wrong_quantity': step.parameters['quantity'] += 1
    elif change == 'wrong_peer': plans[1] = replace(gather, steps=(replace(step, action='idle'),))
    elif change == 'wrong_id':
        plans[1] = replace(gather, id=gather.id + ':other')
        rows[plans[1].id] = rows.pop(gather.id)
        original['gather_plan_id'] = plans[1].id
    elif change == 'start_session': peer['gather_start_evidence']['session_id'] = 'other'
    elif change == 'start_tick': peer['gather_start_evidence']['observed_tick'] -= 1
    elif change == 'raw_tick': peer['raw_prerequisite']['observed_tick'] -= 1

    before = deepcopy((state, plans))
    packet, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert offered == plans and (state, plans) == before
    expected = deepcopy(rows)
    if change is not None:
        del expected[craft.id][key]
    assert packet['candidate_evidence'] == expected
    assert questions[craft.id + '/useful_progress']['instructions'] == useful
    raw_hint = '`raw_prerequisite` binds this bounded gather'
    assert (raw_hint in questions[plans[1].id + '/useful_progress']['instructions']) is (change is None)
    _, sole, _ = question_batch(state, [plans[1]], max_bytes=48000)
    assert ('sole current raw gather' in sole[plans[1].id + '/benefit']['instructions']) is (change is None)

    current = replace(snapshot, inventory=facts['inventory'], factory=facts['factory'],
                      nearby_resources=facts['nearby_resources'])
    rebuilt = deepcopy(rows)
    del rebuilt[craft.id][key]
    add_craft_overlap_evidence(current, plans, rebuilt)
    assert rebuilt == expected
    add_craft_overlap_evidence(current, plans, rows)
    assert rows == expected


@pytest.mark.parametrize('world_kind', ['fle', 'mock'])
@pytest.mark.parametrize('change', [
    'stale_tick', 'stale_plan_tick', 'craft_intent_tick', 'stale_overlap', 'stale_gather_start', 'stale_raw',
    'partial_gears', 'enough_gears', 'enough_labs', 'enough_plates',
    'wrong_deficit', 'missing_entities',
])
def test_furnace_overlap_requires_current_construction_not_ingredient_demand(world_kind, change):
    from jev_factorio.planning.decision_support import add_craft_overlap_evidence
    snapshot, state, plans = furnace_overlap_case(world_kind)
    craft, gather = plans
    rows = state['candidate_evidence']
    row = rows[craft.id]
    assert 'craft_recipe_demand' not in row
    construction = row['machine_construction_prerequisite']
    assert construction['machine_role'] == 'recipe:iron-plate'
    key = 'independent_gather_overlap'
    assert row[key]['gather_plan_id'] == gather.id
    assert row[key]['expected_outputs_locked_until_native_receipt'] == {'stone-furnace': 1}
    packet, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert offered == plans and packet['candidate_evidence'][craft.id][key] == row[key]
    useful = questions[craft.id + '/useful_progress']['instructions']
    assert '`machine_construction_prerequisite`' in useful and 'craft_recipe_demand' not in useful
    trimmed, _, _ = question_batch(state, [craft], max_bytes=48000)
    assert key not in trimmed['candidate_evidence'][craft.id]

    comparison_evidence = {
        'stale_overlap': row[key],
        'stale_gather_start': rows[gather.id]['gather_start_evidence'],
        'stale_raw': rows[gather.id]['raw_prerequisite'],
    }
    if change in comparison_evidence:
        comparison_evidence[change]['observed_tick'] -= 1
        before = deepcopy(state)
        packet, questions, offered = question_batch(state, plans, max_bytes=48000)
        assert offered == plans and state == before
        assert packet['candidate_evidence'][craft.id] == {k: v for k, v in row.items() if k != key}
        assert questions[craft.id + '/useful_progress']['instructions'] == useful
        return

    facts = state['facts']
    if change == 'stale_tick': construction['observed_tick'] -= 1
    elif change == 'stale_plan_tick': craft.materials['craft_dependency']['observed_tick'] -= 1
    elif change == 'craft_intent_tick': craft.materials['work_intent']['observed_tick'] -= 1
    elif change == 'partial_gears': facts['inventory']['iron-gear-wheel'] = 3
    elif change == 'enough_gears': facts['inventory']['iron-gear-wheel'] = 10
    elif change == 'enough_labs': facts['inventory']['lab'] = 1
    elif change == 'enough_plates': facts['inventory']['iron-plate'] = 16
    elif change == 'wrong_deficit': construction['edges'][1]['demand']['missing_product_units'] = 0
    elif change == 'missing_entities': del facts['factory']['entities']
    packet, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert offered == plans and key not in packet['candidate_evidence'][craft.id]
    for question in ('candidate', craft.id + '/useful_progress', craft.id + '/benefit'):
        assert '`machine_construction_prerequisite`' not in questions[question]['instructions']
    del row[key]
    current = replace(snapshot, inventory=facts['inventory'], factory=facts['factory'])
    add_craft_overlap_evidence(current, plans, rows)
    assert key not in row


@pytest.mark.parametrize('field', ['session_id', 'craft_plan_id', 'gather_plan_id'])
def test_retained_comparison_needs_the_same_session_and_peer(field):
    _, state, plans = furnace_overlap_case('fle')
    craft, gather = plans
    key = 'independent_gather_overlap'
    state['candidate_evidence'][craft.id][key][field] = 'other'
    packet, questions, _ = question_batch(state, plans, max_bytes=48000)
    assert key not in packet['candidate_evidence'][craft.id]
    assert '`machine_construction_prerequisite`' in questions[craft.id + '/useful_progress']['instructions']
    assert '`raw_prerequisite` binds' in questions[gather.id + '/useful_progress']['instructions']


def test_unmarked_overlap_replays_old_observation_flags_but_still_prunes_missing_peers():
    _, state, plans = furnace_overlap_case('mock')
    craft, gather = plans
    del state['selection_contract']['intermediate_craft_binding']
    del state['candidate_evidence'][craft.id]['intermediate_craft_actor']
    state['facts']['nearby_resources'].clear()
    packet, questions, _ = question_batch(state, plans, max_bytes=48000)
    assert packet['candidate_evidence'] == state['candidate_evidence']
    assert '`raw_prerequisite` binds' in questions[gather.id + '/useful_progress']['instructions']
    trimmed, _, _ = question_batch(state, [craft], max_bytes=48000)
    assert 'independent_gather_overlap' not in trimmed['candidate_evidence'][craft.id]


def test_lookahead_bill_overlap_does_not_require_an_immediate_recipe_path():
    from test_bill_overlap_evidence import bill_case
    snapshot, catalog, plans, crafts = bill_case()
    state = projected_case(snapshot, catalog, plans)
    packet, questions, offered = question_batch(state, plans, max_bytes=64000)
    assert offered == plans
    assert 'may overlap a later independent gather' in questions['candidate']['instructions']
    for craft in crafts:
        assert 'independent_gather_overlap' in packet['candidate_evidence'][craft.id]
    state['facts']['nearby_resources'].clear()
    packet, questions, offered = question_batch(state, plans, max_bytes=64000)
    assert offered == plans
    assert 'may overlap a later independent gather' not in questions['candidate']['instructions']
    for craft in crafts:
        assert 'independent_gather_overlap' not in packet['candidate_evidence'][craft.id]
        assert '`shared_bill_craft`' in questions[craft.id + '/benefit']['instructions']


@pytest.mark.parametrize('change', [None, 'wrong_edge', 'unresearched', 'satisfied_interior'])
def test_current_multihop_branch_rechecks_each_recipe_and_product_deficit(change):
    from test_factory import recipe

    snapshot, catalog, (plan,), _ = case()
    snapshot.researched = ['logistic-science-pack']
    snapshot.inventory['automation-science-pack'] = 0
    catalog.recipes['logistic-science-pack'] = recipe(
        'logistic-science-pack', {'inserter': 1, 'transport-belt': 1}, enabled=False)
    catalog.recipes['inserter'] = recipe(
        'inserter', {'iron-gear-wheel': 1, 'iron-plate': 1, 'electronic-circuit': 1})
    catalog.technologies['logistic-science-pack'] = {'effects': [
        {'type': 'unlock-recipe', 'recipe': 'logistic-science-pack'}]}
    plan.materials['local_objective']['item'] = 'logistic-science-pack'
    plan.materials['craft_dependency']['planner_item_path'] = [
        'logistic-science-pack', 'inserter', 'iron-gear-wheel']
    if change == 'wrong_edge':
        # Both recipes are real and the second consumes gears, but the first
        # does not consume this intermediate.
        plan.materials['craft_dependency']['planner_item_path'][1] = 'automation-science-pack'
    state = context(snapshot, catalog, [plan])
    if change == 'unresearched': state['facts']['researched'] = []
    if change == 'satisfied_interior': state['facts']['inventory']['inserter'] = 20
    if change is not None:
        assert_no_intermediate_guidance(state, plan)
    else:
        proof = state['candidate_evidence'][plan.id]['craft_recipe_demand']
        edges = proof['recipe_dependency_chain']['edges']
        assert [(edge['product'], edge['ingredient']) for edge in edges] == [
            ('logistic-science-pack', 'inserter'), ('inserter', 'iron-gear-wheel')]
        _, questions, _ = question_batch(state, [plan], max_bytes=48000)
        instructions = questions[plan.id + '/useful_progress']['instructions']
        assert 'craft_recipe_demand' in instructions and 'recipe_dependency_chain' in instructions
        assert 'level 1' not in instructions and 'level-1' not in instructions


def test_direct_target_and_partial_intermediate_use_current_inventory_demand():
    snapshot, catalog, plans, _ = case(); plan = plans[0]
    snapshot.inventory['iron-gear-wheel'] = 15
    plan = replace(plan, steps=(replace(plan.steps[0], threshold=20, costs={'iron-plate': 10},
        parameters={**plan.steps[0].parameters, 'batches': 5}),))
    proof = craft_demand(snapshot, catalog, plan)
    assert proof['remaining_product_deficit'] == proof['expected_product_after_receipt'] == 5
    snapshot.inventory['iron-gear-wheel'] = 20
    materials = deepcopy(plan.materials)
    materials['craft_dependency'].update(recipe='automation-science-pack', product='automation-science-pack',
                                         planner_item_path=['automation-science-pack'])
    direct = replace(plan, id='science', materials=materials, steps=(replace(plan.steps[0],
        item='automation-science-pack', threshold=20, costs={'iron-gear-wheel': 20, 'copper-plate': 20},
        parameters={**plan.steps[0].parameters, 'recipe': 'automation-science-pack', 'batches': 20}),))
    proof = craft_demand(snapshot, catalog, direct)
    assert proof['recipe_dependency_chain'] is None and proof['remaining_product_deficit'] == 20
    state = context(snapshot, catalog, [direct])
    assert qualified_craft_demand(direct, state['facts'], state['candidate_evidence']['science'])


def test_native_evidence_has_no_alias_to_snapshot_or_catalog():
    snapshot, catalog, plans, _ = case()
    before = deepcopy(snapshot.__dict__); recipes = deepcopy(catalog.recipes)
    proof = craft_demand(snapshot, catalog, plans[0])
    proof['native_craft_recipe']['ingredients'][0]['amount'] = 999
    proof['recipe_dependency_chain']['edges'][0]['recipe']['ingredients'][0]['amount'] = 999
    assert snapshot.__dict__ == before and catalog.recipes == recipes


def controller_request(snapshot, catalog, plans, recorded_answers=None):
    from test_capital_investments import Backend
    from jev_factorio.controller import HierarchicalLoop
    from jev_factorio.jev_client import MockJevClient

    requests = []

    class Recorded:
        def evaluate(self, packet, questions):
            requests.append((packet, questions))
            if recorded_answers is not None:
                return deepcopy(recorded_answers)
            answers = MockJevClient().evaluate(packet, questions)
            answers[plans[0].id + '/useful_progress'] = {
                'type': 'choice', 'choice': 'unsupported', 'confidence': .15,
                'probabilities': {'useful': .42, 'unsupported': .58},
            }
            return answers

    backend = Backend(catalog, snapshot)
    loop = HierarchicalLoop(backend, Recorded(), policy='jev', target='rocket_launch',
                            factory_scheduling='ready-work', tick_seconds=0)
    loop.catalog = catalog
    loop.memory = loop.memory_type(snapshot.session_id, 'rocket_launch', active_goal='rocket_launch', last_tick=snapshot.tick)
    loop._observe = lambda *args, **kwargs: deepcopy(snapshot)
    loop._refresh_goals = lambda s: setattr(loop.memory, 'active_goal', 'rocket_launch')
    loop._work_candidates = lambda s: (plans, '')
    result = loop.step()
    assert len(requests) == 1 and backend.calls == [] and result['action'] == 'observe'
    assert result['decision']['reason'] == 'Candidate evidence insufficient'
    return requests[0]


def test_actual_controller_request_projects_craft_catalog_and_preserves_strict_gate():
    snapshot, catalog, plans, data = case()
    packet, questions = controller_request(snapshot, catalog, plans, data['recorded_answers'])
    assert 'craft_recipe_demand' in questions[plans[0].id+'/useful_progress']['instructions']
    assert 'iron-gear-wheel' in packet['facts']['factory']['recipe_dependency_catalog']['recipes']


@pytest.mark.parametrize('world_kind', ['fle', 'mock'])
def test_controller_preserves_sole_furnace_craft_and_projects_native_catalog(world_kind):
    from test_machine_construction_prerequisite import craft_case
    snapshot, catalog, plan = craft_case()
    if world_kind == 'fle':
        bind_native_actor(snapshot, catalog)
    packet, questions = controller_request(snapshot, catalog, [plan])
    row = packet['candidate_evidence'][plan.id]
    assert 'craft_recipe_demand' not in row
    assert row['machine_construction_prerequisite']['machine_item'] == 'stone-furnace'
    if world_kind == 'fle':
        observed = packet['facts']['factory']['recipe_dependency_catalog']
        assert 'stone-furnace' in observed['machines'] and 'iron-plate' in observed['recipes']
    for key in ('candidate', plan.id + '/useful_progress', plan.id + '/benefit'):
        assert '`machine_construction_prerequisite`' in questions[key]['instructions']
    assert 'Prefer this bounded craft' in questions['candidate']['instructions']
