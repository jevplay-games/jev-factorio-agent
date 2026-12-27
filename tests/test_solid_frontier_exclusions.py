"""Replay rejects contradictory ordinary-frontier exclusion evidence."""
from copy import deepcopy
from dataclasses import asdict, replace

import pytest

from jev_factorio.skills import Plan, Step
from jev_factorio.solid_funding_evidence import funding_history_issues
from test_solid_kit_acquisition import kit_loop


@pytest.fixture(scope='module')
def ordinary_frontier(tmp_path_factory):
    loop, backend = kit_loop(tmp_path_factory.mktemp('frontier'))
    assert loop.step()['verified']
    chosen = Plan('ordinary-gears', 'rocket_launch', 'Ordinary production', (
        Step('factory_craft', 'inventory', 'iron-gear-wheel',
             backend.state.inventory.get('iron-gear-wheel', 0) + 1,
             costs={'iron-plate': 2}, parameters={'recipe': 'iron-gear-wheel', 'batches': 1}),))
    duplicate = replace(chosen, id='duplicate-gears')
    other = Plan('other-craft', 'rocket_launch', 'Other production', (
        Step('factory_craft', 'inventory', 'copper-cable', 2,
             costs={'copper-plate': 1}, parameters={'recipe': 'copper-cable', 'batches': 1}),))
    rejected = replace(other, id='exhausted-craft')
    loop.memory.failures[rejected.id] = 2
    loop._compile_candidates = lambda snapshot: ([chosen, duplicate, other, rejected], '')
    initial = asdict(loop.memory)
    record = loop.step()
    final = asdict(loop.memory)
    assert record['verified']
    assert not funding_history_issues(initial, [record], final)
    return initial, record, final


def test_valid_frontier_and_dropped_alternative(ordinary_frontier):
    initial, record, final = deepcopy(ordinary_frontier)
    diagnostics = record['planning_diagnostics']
    assert diagnostics['duplicate_plan_ids'] == ['duplicate-gears']
    assert len(diagnostics['ranked_plan_ids']) == 2
    assert not funding_history_issues(initial, [record], final)
    # The capture may omit an otherwise eligible alternative from ranking.
    selected = record['decision']['plan_id']
    diagnostics['ranked_plan_ids'] = [selected]
    diagnostics['candidate_frontier'] = [row for row in diagnostics['candidate_frontier'] if row['id'] == selected]
    assert not funding_history_issues(initial, [record], final)
    alternative = next(key for key in diagnostics['eligible_plan_ids']
                       if key not in {selected, 'duplicate-gears'})
    diagnostics['deferred_plan_ids'] = [alternative]
    diagnostics['defer_reason'] = 'deferred for a ready craft'
    assert not funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('change', [
    'ranked_rejected', 'ranked_deferred', 'other_ineligible', 'other_ungenerated',
    'malformed_rejection', 'wrong_reason', 'low_failures', 'negative_failures',
    'bool_failures', 'float_failures', 'huge_failures', 'unknown_rejection', 'duplicate_rejection',
    'missing_rejection', 'unknown_duplicate', 'ranked_duplicate', 'unknown_deferred',
    'deferred_duplicate', 'malformed_generated', 'malformed_eligible',
])
def test_contradictory_exclusions_are_rejected(ordinary_frontier, change):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    selected = record['decision']['plan_id']
    other = next(key for key in d['ranked_plan_ids'] if key != selected)
    rejection = {'plan_id': other, 'reason': 'plan_failure_budget', 'failures': 2}
    if change == 'ranked_rejected': d['failure_budget_rejections'].append(rejection)
    elif change == 'ranked_deferred': d['deferred_plan_ids'].append(other)
    elif change == 'other_ineligible': d['eligible_plan_ids'].remove(other)
    elif change == 'other_ungenerated': d['generated_plan_ids'].remove(other)
    elif change == 'malformed_rejection': d['failure_budget_rejections'].append({'plan_id': other})
    elif change == 'wrong_reason': d['failure_budget_rejections'][0]['reason'] = 'other'
    elif change in ('low_failures', 'negative_failures', 'bool_failures', 'float_failures', 'huge_failures'):
        d['failure_budget_rejections'][0]['failures'] = {'low_failures': 1, 'negative_failures': -1, 'bool_failures': True, 'float_failures': 2.0, 'huge_failures': 2**53}[change]
    elif change == 'unknown_rejection': d['failure_budget_rejections'][0]['plan_id'] = 'unknown'
    elif change == 'duplicate_rejection': d['failure_budget_rejections'].append(deepcopy(d['failure_budget_rejections'][0]))
    elif change == 'missing_rejection': d['failure_budget_rejections'].clear()
    elif change == 'unknown_duplicate': d['duplicate_plan_ids'].append('unknown')
    elif change == 'ranked_duplicate': d['duplicate_plan_ids'].append(other)
    elif change == 'unknown_deferred': d['deferred_plan_ids'].append('unknown')
    elif change == 'deferred_duplicate': d['deferred_plan_ids'].append('duplicate-gears')
    elif change == 'malformed_generated': d['generated_plan_ids'].append(None)
    elif change == 'malformed_eligible': d['eligible_plan_ids'].append([])
    assert funding_history_issues(initial, [record], final)


def test_duplicate_id_can_survive_duplicate_collapse(ordinary_frontier):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    selected = record['decision']['plan_id']
    d['generated_plan_ids'].append(selected)
    d['eligible_plan_ids'].append(selected)
    d['duplicate_plan_ids'].append(selected)
    assert not funding_history_issues(initial, [record], final)


def test_exhausted_ranked_alternative_is_rejected(ordinary_frontier):
    initial, record, final = deepcopy(ordinary_frontier)
    other = next(key for key in record['planning_diagnostics']['ranked_plan_ids']
                 if key != record['decision']['plan_id'])
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets[other] = 2
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('count', [3, 4])
def test_ordinary_rejection_count_must_match_budget(ordinary_frontier, count):
    initial, record, final = deepcopy(ordinary_frontier)
    record['planning_diagnostics']['failure_budget_rejections'][0]['failures'] = count
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


def test_first_eligible_cannot_be_a_duplicate(ordinary_frontier):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    for field in ('generated_plan_ids', 'eligible_plan_ids'):
        d[field].remove('duplicate-gears')
        d[field].insert(0, 'duplicate-gears')
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


def test_duplicates_follow_eligible_order(ordinary_frontier):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    d['generated_plan_ids'].append('another-duplicate')
    d['eligible_plan_ids'].append('another-duplicate')
    d['duplicate_plan_ids'].insert(0, 'another-duplicate')
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('kind', ['connection', 'coal'])
def test_aggregated_rejection_counts(ordinary_frontier, kind):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    if kind == 'connection':
        rejected = 'factory:factory_connect:identity'
        extra = 'factory:factory_connect:'
    else:
        site = '{"name":"coal","surface_index":1,"position":{"x":0,"y":0}}'
        rejected = 'factory:factory_gather:coal:target:10:site:' + site
        extra = 'factory:factory_gather:coal:target:20:site:' + site
    d['generated_plan_ids'][-1] = rejected
    d['failure_budget_rejections'][0].update(plan_id=rejected, failures=3)
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        del budgets['exhausted-craft']
        budgets[rejected] = 1
        budgets[extra] = 3 if kind == 'connection' else 2
    assert not funding_history_issues(initial, [record], final)
    d['failure_budget_rejections'][0]['failures'] = 4
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)
