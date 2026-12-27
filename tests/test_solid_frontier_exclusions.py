"""Replay rejects contradictory ordinary-frontier exclusion evidence."""
from copy import deepcopy
from dataclasses import asdict, replace

import pytest

from jev_factorio.skills import Plan, Step
from jev_factorio.solid_funding_evidence import funding_history_issues, _ordinary_frontier_matches
from jev_factorio.telemetry import fingerprint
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


def test_connection_attribution_floor_and_changed_receipts(ordinary_frontier):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    legacy = 'factory:factory_connect:'
    derived = legacy + 'a' * 64
    other = next(k for k in d['ranked_plan_ids'] if k != record['decision']['plan_id'])
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'ranked_plan_ids'):
        d[field] = [derived if k == other else k for k in d[field]]
    next(row for row in d['candidate_frontier'] if row['id'] == other)['id'] = derived
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets.update({legacy: 3, derived: 0})
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)
    attributed = legacy + 'b' * 64
    receipt = {'count': 3, 'allocations': {attributed: 3}, 'evidence': 'verified'}
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets[attributed] = 3
    initial['connection_failure_attribution'] = final['connection_failure_attribution'] = {legacy: receipt}
    assert not funding_history_issues(initial, [record], final)
    unrelated = 'unrelated:factory:factory_connect:'
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets.update({unrelated: 1, unrelated + 'c' * 64: 1})
    initial['connection_failure_attribution'] = {legacy: receipt, unrelated: {
        'count': 1, 'allocations': {unrelated + 'c' * 64: 1}, 'evidence': 'verified'}}
    assert not funding_history_issues(initial, [record], final)
    definition = next(e['definition'] for e in record['history']
                      if e.get('kind') == 'plan_committed' and e['plan'] == record['decision']['plan_id'])
    intermediate = dict(initial['failures'])
    del intermediate[unrelated]
    assert _ordinary_frontier_matches(record, definition, intermediate,
                                      initial['connection_failure_attribution'],
                                      final['connection_failure_attribution'], None)
    initial['connection_failure_attribution'] = {}
    assert not funding_history_issues(initial, [record], final)


def test_connection_rejection_uses_stable_floor(ordinary_frontier):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    legacy = 'factory:factory_connect:'
    derived = legacy + 'a' * 64
    d['generated_plan_ids'][-1] = derived
    d['failure_budget_rejections'][0].update(plan_id=derived, failures=2)
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets.update({legacy: 3, derived: 2})
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)
    d['failure_budget_rejections'][0]['failures'] = 3
    assert not funding_history_issues(initial, [record], final)
    attributed = legacy + 'b' * 64
    receipt = {'count': 3, 'allocations': {attributed: 3}, 'evidence': 'verified'}
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets[attributed] = 3
    initial['connection_failure_attribution'] = final['connection_failure_attribution'] = {legacy: receipt}
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)
    d['failure_budget_rejections'][0]['failures'] = 2
    assert not funding_history_issues(initial, [record], final)


def test_invented_craft_deferral_is_rejected(ordinary_frontier):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    selected = record['decision']['plan_id']
    other = next(key for key in d['ranked_plan_ids'] if key != selected)
    d['ranked_plan_ids'] = [selected]
    d['candidate_frontier'] = [row for row in d['candidate_frontier'] if row['id'] == selected]
    d['deferred_plan_ids'] = [other]
    d['defer_reason'] = 'deferred for a ready craft'
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


def test_selected_coal_service_budget_and_repeated_id(ordinary_frontier):
    _, record, _ = deepcopy(ordinary_frontier)
    event = next(e for e in record['history'] if e.get('kind') == 'plan_committed' and e['plan'] == record['decision']['plan_id'])
    definition = event['definition']
    site = '{"name":"coal","surface_index":1,"position":{"x":0,"y":0}}'
    key = 'factory:factory_gather:coal:target:10:site:' + site
    second = 'factory:factory_gather:coal:target:20:site:' + site
    old = definition['id']
    definition['id'] = key
    definition['materials'] = {'fuel_service': True}
    definition['steps'][0].update(action='factory_gather', parameters={'resource': 'coal', 'quantity': 10})
    d = record['planning_diagnostics']
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'ranked_plan_ids'):
        d[field] = [key if k == old else k for k in d[field]]
    row = next(row for row in d['candidate_frontier'] if row['id'] == old)
    row.update(id=key, sha256=fingerprint(definition))
    budgets = {key: 1, second: 1, 'exhausted-craft': 2}
    assert not _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)
    definition['materials'] = {}
    row['sha256'] = fingerprint(definition)
    assert _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)
    definition['materials'] = {'fuel_service': True}
    row['sha256'] = fingerprint(definition)
    d['generated_plan_ids'].append(key)
    d['eligible_plan_ids'].append(key)
    d['duplicate_plan_ids'].append(key)
    assert _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)


def test_real_deferral_and_observable_conditions(ordinary_frontier):
    from test_bill_craft_defer import frontier, context, memory
    from jev_factorio.planning.decision_support import defer_gather_until_bill_craft
    state, data, plans = frontier()
    retained, reason = defer_gather_until_bill_craft(plans, context(state, data, plans), state, memory(state))
    gather, craft = plans
    assert retained == [craft]
    _, record, _ = deepcopy(ordinary_frontier)
    record['policy'] = 'jev'
    d = record['planning_diagnostics']
    d.update(generated_plan_ids=[gather.id, craft.id], eligible_plan_ids=[gather.id, craft.id],
             duplicate_plan_ids=[], deferred_plan_ids=[gather.id], defer_reason=reason,
             ranked_plan_ids=[craft.id], failure_budget_rejections=[],
             candidate_frontier=[{'id': craft.id, 'sha256': fingerprint(craft.to_dict())}])
    definition = craft.to_dict()
    assert _ordinary_frontier_matches(record, definition, {}, {}, {}, None)
    for change in ('policy', 'funding', 'reason', 'count', 'action', 'no_deferral_reason'):
        altered, plan, funding = deepcopy(record), deepcopy(definition), None
        diag = altered['planning_diagnostics']
        if change == 'policy': altered['policy'] = 'deterministic'
        elif change == 'funding': funding = {'active': True}
        elif change == 'reason': diag['defer_reason'] = 'invented'
        elif change == 'count':
            diag['generated_plan_ids'].append('third')
            diag['eligible_plan_ids'].append('third')
        elif change == 'action':
            plan['steps'][0]['action'] = 'factory_craft'
            plan['steps'][0]['parameters'].pop('receipt')
            diag['candidate_frontier'][0]['sha256'] = fingerprint(plan)
        else: diag['deferred_plan_ids'] = []
        assert not _ordinary_frontier_matches(altered, plan, {}, {}, {}, funding), change
