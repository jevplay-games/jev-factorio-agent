"""Offline contract regressions; these do not assert live model approval."""
from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio.jev_client import MockJevClient
from jev_factorio.judgments import question_batch, select_plan
from jev_factorio.planning.bootstrap_chain import catalog_projection
from jev_factorio.planning.decision_support import scheduling_context
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_factory import catalog, recipe, snapshot


def craft_batch():
    data = catalog()
    state = snapshot(world_kind='fle', game_version=data.version,
                     inventory={'iron-plate': 40, 'copper-plate': 20})
    state.factory.update(tick=state.tick, craft_jobs_protocol=1, craft_job_actor={
        'session_id': state.session_id, 'player_index': 1, 'unit_number': 1,
        'surface_index': 1, 'force_index': 1,
    })
    data.recipes['iron-gear-wheel'] = recipe('iron-gear-wheel', {'iron-plate': 2})
    data.recipes['automation-science-pack'] = recipe(
        'automation-science-pack', {'iron-gear-wheel': 1, 'copper-plate': 1})
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    planner._set_focus('automation-science-pack', 20)
    plan = planner._need('automation-science-pack', 20)
    assert plan.steps[0].item == 'iron-gear-wheel'
    step = plan.steps[0]
    plan = replace(plan, steps=(replace(
        step, action='factory_craft_job', effect='craft_job_complete',
        parameters={**step.parameters, 'receipt': 'gear-test'}),))
    facts = state.for_jev()
    facts['factory']['recipe_dependency_catalog'] = catalog_projection(state, data, [plan])
    return {'facts': facts,
            **scheduling_context(state, data, [plan], 'rocket_launch')}, plan


def useful_instructions(state, plan):
    _, questions, _ = question_batch(state, [plan])
    return questions[plan.id + '/useful_progress']['instructions']


def test_intermediate_dependency_reaches_independent_usefulness():
    state, plan = craft_batch()
    text = useful_instructions(state, plan)
    assert 'craft_recipe_demand' in text and 'recipe_dependency_chain' in text
    assert 'native receipt and fresh postcondition verify' in text
    assert 'only the selected branch, not the entire target bill' in text
    assert 'actor, empty queue and receipt protocol' in text
    assert 'does not establish crafted inventory, target completion or a removed blocker' in text
    assert 'contrary current recipe, inventory or actor facts mean unsupported' in text
    assert 'level 1' not in text and 'level-1' not in text


def test_legacy_binding_keeps_previous_question_text():
    state, plan = craft_batch()
    del state['selection_contract']['intermediate_craft_binding']
    del state['candidate_evidence'][plan.id]['intermediate_craft_actor']
    del state['facts']['factory']['recipe_dependency_catalog']
    text = useful_instructions(state, plan)
    assert '`craft_start_evidence` binds this bounded handcraft' in text
    assert '`craft_dependency` links its intermediate product' in text
    assert 'does not establish crafted inventory, target completion' in text


@pytest.mark.parametrize('field', [
    'input_costs_match_native_recipe', 'inputs_in_inventory_now',
    'recipe_unlocked_and_handcraftable', 'player_connected_and_bound',
    'crafting_queue_empty', 'craft_job_protocol_ready',
    'native_receipt_required_for_completion',
])
def test_contrary_start_evidence_does_not_receive_qualified_guidance(field):
    state, plan = craft_batch()
    state['candidate_evidence'][plan.id]['craft_start_evidence'][field] = False
    text = useful_instructions(state, plan)
    assert 'craft_recipe_demand' not in text
    assert '`craft_dependency` links its intermediate product' not in text


@pytest.mark.parametrize('change', ['stale_start', 'stale_path', 'missing_path',
                                  'wrong_product', 'wrong_target', 'wrong_recipe',
                                  'wrong_basis', 'lookahead', 'unknown'])
def test_stale_or_mismatched_dependency_does_not_receive_guidance(change):
    state, plan = craft_batch()
    row = state['candidate_evidence'][plan.id]
    if change == 'stale_start': row['craft_start_evidence']['observed_tick'] -= 1
    elif change == 'stale_path': row['craft_dependency']['observed_tick'] -= 1
    elif change == 'missing_path': row['craft_dependency'] = None
    elif change == 'wrong_product': row['craft_dependency']['current_craft_product'] = 'pipe'
    elif change == 'wrong_target': row['craft_dependency']['planner_item_path'][0] = 'pipe'
    elif change == 'wrong_recipe': row['craft_start_evidence']['native_recipe'] = 'pipe'
    elif change == 'wrong_basis': row['craft_dependency']['basis'] = 'proposal_only'
    elif change == 'lookahead': row['work_scope'] = 'lookahead'
    else: row['unknowns'] = ['missing actor']
    text = useful_instructions(state, plan)
    assert 'craft_recipe_demand' not in text
    assert '`craft_dependency` links its intermediate product' not in text


def test_guidance_is_bound_to_each_candidate_in_a_multiple_candidate_batch():
    state, plan = craft_batch()
    other = replace(plan, id=plan.id + ':other')
    state = deepcopy(state)
    state['candidate_evidence'][other.id] = deepcopy(state['candidate_evidence'][plan.id])
    state['candidate_evidence'][other.id]['craft_dependency'] = None
    _, questions, offered = question_batch(state, [plan, other])
    assert offered == [plan, other]
    assert 'craft_recipe_demand' in questions[plan.id + '/useful_progress']['instructions']
    assert 'craft_recipe_demand' not in questions[other.id + '/useful_progress']['instructions']
    assert '`craft_dependency` links' not in questions[other.id + '/useful_progress']['instructions']


def test_recorded_contrary_answer_still_rejects_the_qualified_craft():
    state, plan = craft_batch()

    class Contrary(MockJevClient):
        def evaluate(self, state, questions):
            answers = super().evaluate(state, questions)
            # The native blocked decision's independent usefulness distribution.
            answers[plan.id + '/useful_progress'] = {
                'type': 'choice', 'choice': 'unsupported', 'confidence': .15,
                'probabilities': {'useful': .42, 'unsupported': .58},
            }
            return answers

    decision = select_plan(Contrary(), state, [plan])
    assert decision.plan_id is None
    assert 'no_demonstrated_progress' in decision.diagnostics['candidate_rejections'][plan.id]
