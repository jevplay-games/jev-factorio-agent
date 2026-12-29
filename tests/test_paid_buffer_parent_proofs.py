"""Damaged parent annotations must not qualify or interrupt decisions."""
from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio.planning.buffer_demand import (
    commissioning_purpose, purpose, qualified, qualified_commissioning,
)
from test_buffer_component_demand import captured, context
from test_buffer_commissioning_demand import frontier


@pytest.fixture(params=['component', 'commissioning'])
def evidence(request):
    if request.param == 'component':
        snapshot, catalog, loop = captured()
        plans, state = context(snapshot, catalog, loop)
        plan = next(p for p in plans if 'buffer_component_demand' in (p.materials or {}))
        return snapshot, catalog, plan, state, 'buffer_component_demand', 'buffer_component_parent_purpose', purpose, qualified
    snapshot, catalog, _, _, state, plan = frontier()
    return snapshot, catalog, plan, state, 'buffer_commissioning_demand', 'buffer_commissioning_parent_purpose', commissioning_purpose, qualified_commissioning


@pytest.mark.parametrize('path', [[], None, 'iron-plate', ['only'], [[], 'iron-plate'],
                                   ['a'] * 33, ['a', 'a', 'iron-plate']])
def test_damaged_path_loses_purpose_without_exception(evidence, path):
    snapshot, catalog, plan, state, marker, _, rebuild, qualifies = evidence
    materials = deepcopy(plan.materials)
    materials[marker]['parent_item_path'] = path
    broken = replace(plan, materials=materials)
    assert rebuild(snapshot, catalog, broken) is None
    assert not qualifies(broken, state['facts'], state['candidate_evidence'][plan.id])


@pytest.mark.parametrize('mutation', ['nested_bool', 'count_bool', 'nested_float', 'paid_unit', 'schema_bool', 'schema_float', 'tick_float'])
def test_rebuilt_proof_and_catalog_require_exact_types(evidence, mutation):
    _, _, plan, state, _, proof_key, _, qualifies = evidence
    facts = deepcopy(state['facts'])
    row = deepcopy(state['candidate_evidence'][plan.id])
    assert qualifies(plan, facts, row)
    proof = row[proof_key]
    if mutation == 'nested_bool':
        proof['parent_recipe_demand']['schema'] = True
    elif mutation == 'count_bool':
        proof['parent_recipe_demand']['edges'][0]['buffered'] = False
    elif mutation == 'nested_float':
        edge = proof['parent_recipe_demand']['edges'][0]
        edge['batches'] = float(edge['batches'])
    elif mutation == 'paid_unit':
        paid = next(iter(proof['paid_parts'].values()))
        paid['unit_number'] = float(paid['unit_number'])
    elif mutation == 'schema_bool':
        facts['factory']['recipe_dependency_catalog']['schema'] = True
    elif mutation == 'schema_float':
        facts['factory']['recipe_dependency_catalog']['schema'] = 1.0
    else:
        facts['factory']['recipe_dependency_catalog']['tick'] = float(facts['tick'])
    assert not qualifies(plan, facts, row)


def test_invalid_proof_removes_explanation_without_changing_the_action(evidence):
    from jev_factorio.judgments import question_batch

    _, _, plan, state, _, proof_key, _, _ = evidence
    state = deepcopy(state)
    row = state['candidate_evidence'][plan.id]
    row[proof_key]['parent_recipe_demand']['schema'] = True
    before = deepcopy(plan.steps)
    _, questions, offered = question_batch(state, [plan], max_bytes=48000)
    assert plan.id in [candidate.id for candidate in offered]
    assert proof_key not in questions[plan.id + '/useful_progress']['instructions']
    assert plan.steps == before
