"""Replay rejects contradictory ordinary-frontier exclusion evidence."""
from copy import deepcopy
from dataclasses import asdict, replace

import pytest

from jev_factorio.skills import Plan, Step
from jev_factorio.solid_routes import MAX_BELTS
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


@pytest.mark.parametrize('part', ['receive', 'send', 'belt:1', f'belt:{MAX_BELTS}'])
def test_alternative_kit_requires_open_construction_budget(ordinary_frontier, part):
    initial, record, final = deepcopy(ordinary_frontier)
    project = initial['solid_funding']['key']
    kit = project + ':kit'
    d = record['planning_diagnostics']
    other = next(key for key in d['ranked_plan_ids'] if key != record['decision']['plan_id'])
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'ranked_plan_ids'):
        d[field][d[field].index(other)] = kit
    next(row for row in d['candidate_frontier'] if row['id'] == other)['id'] = kit
    budgets = (initial['failures'], record['failure_budgets'], final['failures'])
    for counts in budgets:
        counts[project + ':' + part] = 1
        counts[f'{project}:belt:{MAX_BELTS + 1}'] = 2
    assert not funding_history_issues(initial, [record], final)
    for counts in budgets:
        counts[project + ':' + part] = 2
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)
    # An eligible alternative must pass the same gate even if ranking dropped it.
    d['ranked_plan_ids'].remove(kit)
    d['candidate_frontier'] = [row for row in d['candidate_frontier'] if row['id'] != kit]
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('expired_at_selection', [False, True])
def test_expired_kit_budget_at_ordinary_selection(tmp_path, expired_at_selection):
    loop, backend = kit_loop(tmp_path)
    assert loop.step()['verified']
    funding = loop.memory.solid_funding
    kit = next(p for p in loop._work_candidates(backend.observe())[0] if p.id == funding['key'] + ':kit')
    craft = Plan('ordinary-gears', 'rocket_launch', 'Ordinary production', (
        Step('factory_craft', 'inventory', 'iron-gear-wheel',
             backend.state.inventory.get('iron-gear-wheel', 0) + 1,
             costs={'iron-plate': 2}, parameters={'recipe': 'iron-gear-wheel', 'batches': 1}),))
    loop.memory.failures[craft.id] = 1
    initial = asdict(loop.memory)
    assert kit.id not in initial['failures']
    loop._work_candidates = lambda snapshot: ([craft, kit], '')
    loop._fallback_plan = lambda plans: next(p for p in plans if p.id == craft.id)

    # Both budgets end at two. Only the kit can already be spent at selection.
    def before_observe():
        if expired_at_selection or loop.memory.active_plan:
            backend.state.tick = backend.state.factory['solid_routes']['tick'] = funding['deadline_tick']
        if loop.memory.active_plan:
            backend.state.inventory['iron-plate'] = 0

    backend.before_observe = before_observe
    record = loop.step()
    final = asdict(loop.memory)
    assert record['decision']['plan_id'] == craft.id
    assert record['failure_budgets'] == {kit.id: 2, craft.id: 2}
    assert not funding_history_issues(initial, [record], final)
    assert initial['failures'] == {craft.id: 1}
    d = record['planning_diagnostics']
    if expired_at_selection:
        assert d['failure_budget_rejections'] == [
            {'plan_id': kit.id, 'reason': 'plan_failure_budget', 'failures': 2}]
        d['failure_budget_rejections'].clear()
        d['eligible_plan_ids'].append(kit.id)
        d['ranked_plan_ids'].append(kit.id)
        d['candidate_frontier'].append({'id': kit.id, 'sha256': fingerprint(kit.to_dict())})
        assert funding_history_issues(initial, [record], final) == ['solid_funding_ordinary_frontier_unproven']
    else:
        assert kit.id in d['ranked_plan_ids']

    # Swapping the release and commit either postpones a release already due
    # or brings a later pre-dispatch observation forward into selection.
    history = final['history']
    assert {e['kind'] for e in history[-3:-1]} == {'solid_kit_abandoned', 'plan_committed'}
    history[-3], history[-2] = history[-2], history[-3]
    record['history'] = history[-8:]
    assert 'solid_funding_abandonment_not_reconciled' in funding_history_issues(initial, [record], final)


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


@pytest.mark.parametrize('direct', [0, 2])
def test_changed_attribution_requires_one_state_per_prefix(ordinary_frontier, direct):
    initial, record, final = deepcopy(ordinary_frontier)
    d = record['planning_diagnostics']
    legacy = 'factory:factory_connect:'
    a, b, c = [legacy + letter * 64 for letter in 'abc']
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets.update({legacy: 3, a: direct, b: 0, c: 3})
    final['connection_failure_attribution'] = {
        legacy: {'count': 3, 'allocations': {c: 3}, 'evidence': 'verified'}}
    d['generated_plan_ids'].extend([a, b])
    if direct:
        d['failure_budget_rejections'].append(
            {'plan_id': a, 'reason': 'plan_failure_budget', 'failures': direct})
    else:
        d['eligible_plan_ids'].append(a)
    d['eligible_plan_ids'].append(b)
    assert not funding_history_issues(initial, [record], final)
    d['eligible_plan_ids'].pop()
    d['failure_budget_rejections'].append(
        {'plan_id': b, 'reason': 'plan_failure_budget', 'failures': 3})
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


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
    assert not _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)
    d['duplicate_plan_ids'].append(key)
    assert _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)
    # The discarded copy must precede the other duplicate, so the last
    # occurrence supplied both the selected definition and the budget.
    for field in ('generated_plan_ids', 'eligible_plan_ids'):
        d[field].insert(d[field].index('duplicate-gears'), key)
    d['duplicate_plan_ids'].reverse()
    assert not _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)


@pytest.fixture
def bill_deferral(ordinary_frontier):
    from test_bill_craft_defer import frontier, context, memory
    from jev_factorio.planning.decision_support import defer_gather_until_bill_craft
    state, data, plans = frontier()
    retained, reason = defer_gather_until_bill_craft(plans, context(state, data, plans), state, memory(state))
    gather, craft = plans
    assert retained == [craft]
    _, record, _ = deepcopy(ordinary_frontier)
    record['policy'] = 'jev'
    record['state'] = state.for_jev()
    record['factory_scheduling'] = 'ready-work'
    record['solid_funding'] = None
    d = record['planning_diagnostics']
    d.update(observed_tick=state.tick, candidate_evidence=context(state, data, retained)['candidate_evidence'],
             generated_plan_ids=[gather.id, craft.id], eligible_plan_ids=[gather.id, craft.id],
             duplicate_plan_ids=[], deferred_plan_ids=[gather.id], defer_reason=reason,
             ranked_plan_ids=[craft.id], failure_budget_rejections=[],
             candidate_frontier=[{'id': craft.id, 'sha256': fingerprint(craft.to_dict())}])
    return record, craft.to_dict()


@pytest.mark.parametrize('change', [
    'missing_bill', 'goal', 'local_item', 'local_amount', 'scope', 'stale', 'basis',
    'product', 'quantity', 'shortfall', 'inventory', 'queue', 'successor', 'capital',
    'paid_route', 'connector', 'reservations', 'coal_funding', 'native_output', 'demand', 'locked',
])
def test_bill_deferral_requires_current_evidence(bill_deferral, change):
    record, plan = bill_deferral
    materials = plan['materials']
    local = materials['local_objective']
    bill = materials['shared_bill_craft']
    if change == 'missing_bill': del materials['shared_bill_craft']
    elif change == 'goal': local['ultimate_goal'] = 'other'
    elif change == 'local_item': local['item'] = 'stone'
    elif change == 'local_amount': local['inventory_target'] = True
    elif change == 'scope': materials['work_intent']['scope'] = 'immediate'
    elif change == 'stale': bill['observed_tick'] -= 1
    elif change == 'basis': bill['basis'] = 'invented'
    elif change == 'product': bill['craft_item'] = 'stone'
    elif change == 'quantity': bill['planned_product_units'] += 2
    elif change == 'shortfall': bill['bill_inventory_target'] += 1
    elif change == 'inventory': record['state']['inventory'][bill['craft_item']] = 1
    elif change == 'queue': record['state']['factory']['crafting_queue'] = 1
    elif change == 'successor': record['successor_projects'] = {'source': {}}
    elif change == 'capital': record['capital_investment'] = {}
    elif change == 'paid_route':
        record['state']['factory']['solid_routes'] = {'routes': {'route': {'state': 'building'}}}
    elif change == 'connector': record['connector_ownership'] = {'routes': {'route': {}}}
    elif change == 'reservations': record['reservations'] = {'owner': {'coal': 1}}
    elif change == 'coal_funding': record['coal_funding'] = {}
    elif change == 'locked':
        evidence = record['planning_diagnostics']['candidate_evidence'][plan['id']]
        evidence['craft_start_evidence']['recipe_unlocked_and_handcraftable'] = False
    elif change == 'native_output':
        evidence = record['planning_diagnostics']['candidate_evidence'][plan['id']]
        evidence['craft_start_evidence']['expected_products_after_native_verification'] = {}
    elif change == 'demand': bill['bill_inventory_target'] -= 1
    record['planning_diagnostics']['candidate_frontier'][0]['sha256'] = fingerprint(plan)
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)


def test_bill_deferral_requires_candidate_evidence(bill_deferral):
    record, plan = bill_deferral
    del record['planning_diagnostics']['candidate_evidence']
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)


@pytest.mark.parametrize('field, value', [
    ('work_scope', 'immediate'),
    ('unknowns', ['recipe']),
    ('urgency', 1),
    ('urgency', False),
    ('urgency', 0.0),
    ('research_deadline_tick', 100),
])
def test_bill_deferral_rejects_conflicting_craft_schedule(bill_deferral, field, value):
    record, plan = bill_deferral
    record['planning_diagnostics']['candidate_evidence'][plan['id']][field] = value
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)


def test_real_deferral_and_observable_conditions(bill_deferral):
    record, definition = bill_deferral
    assert _ordinary_frontier_matches(record, definition, {}, {}, {}, None)
    assert not _ordinary_frontier_matches(record, definition, {}, {}, {}, None, committed=True)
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


def test_changed_receipt_must_be_funded_at_selection(ordinary_frontier):
    _, record, _ = deepcopy(ordinary_frontier)
    definition = next(e['definition'] for e in record['history']
                      if e.get('kind') == 'plan_committed' and e['plan'] == record['decision']['plan_id'])
    diag = record['planning_diagnostics']
    legacy = 'factory:factory_connect:'
    a, b = [legacy + letter * 64 for letter in 'ab']
    diag['generated_plan_ids'].append(a)
    diag['eligible_plan_ids'].append(a)
    receipt = {legacy: {'count': 3, 'allocations': {b: 3}, 'evidence': 'verified'}}
    budgets = {'exhausted-craft': 2, legacy: 3, b: 0}
    assert not _ordinary_frontier_matches(record, definition, budgets, {}, receipt, None)
    budgets[b] = 3
    assert _ordinary_frontier_matches(record, definition, budgets, {}, receipt, None)


@pytest.mark.parametrize('change', ['no_resources', 'wrong_resource', 'no_target', 'wrong_site', 'inventory', 'craft_id'])
def test_deferred_gather_requires_observed_identity(bill_deferral, change):
    record, plan = bill_deferral
    d = record['planning_diagnostics']
    gather = d['deferred_plan_ids'][0]
    if change == 'no_resources': record['state']['nearby_resources'] = {}
    elif change == 'wrong_resource': record['state']['nearby_resources'].pop('iron-ore')
    elif change == 'no_target': record['state']['factory']['fair_resource_targets'].pop('iron-ore')
    elif change == 'wrong_site': record['state']['factory']['fair_resource_targets']['iron-ore']['position']['x'] += 1
    elif change == 'inventory': record['state']['inventory']['iron-ore'] = 10000
    else:
        for field in ('generated_plan_ids', 'eligible_plan_ids', 'deferred_plan_ids'):
            d[field] = ['factory:factory_craft:stone' if x == gather else x for x in d[field]]
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)


@pytest.mark.parametrize('demand', [None, {}, {'lab': 0}, {'lab': True}, {'lab': 1.0}, {'lab': -1}])
def test_bill_deferral_requires_bounded_local_demand(bill_deferral, demand):
    record, plan = bill_deferral
    shared = record['planning_diagnostics']['candidate_evidence'][plan['id']]['shared_bill_craft']
    shared['bounded_workload_demands'] = demand
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)


def test_bill_deferral_allows_additional_horizon_demand(bill_deferral):
    record, plan = bill_deferral
    shared = record['planning_diagnostics']['candidate_evidence'][plan['id']]['shared_bill_craft']
    shared['bounded_workload_demands'] = {'lab': 2, 'other': 3}
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)
    record['state']['factory'].update(research='study', research_progress=0.5)
    assert _ordinary_frontier_matches(record, plan, {}, {}, {}, None)
    for progress in (1, -0.1, 1.1, True, '0.5'):
        record['state']['factory']['research_progress'] = progress
        assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)


@pytest.mark.parametrize('shortfall', [0, 1, 3])
def test_deferred_gather_requires_remaining_capacity(bill_deferral, shortfall):
    record, plan = bill_deferral
    record['state']['inventory']['iron-ore'] = 1
    record['state']['factory']['inventory_insertable'] = {'iron-ore': 3 - shortfall}
    assert _ordinary_frontier_matches(record, plan, {}, {}, {}, None) == (shortfall == 0)


@pytest.mark.parametrize('change', ['zero', 'missing', 'wrong_site', 'valid', 'removed'])
def test_deferred_gather_remainder_requires_progress(bill_deferral, change):
    from test_bill_craft_defer import frontier

    state, _, (gather, _) = frontier()
    record, plan = bill_deferral
    carried = 0 if change == 'zero' else 1
    record['state']['inventory']['iron-ore'] = carried
    receipt = dict(kind='gather_partial_progress', session_id=state.session_id,
                   tick=state.tick, started_tick=0, attempt_id='partial', step_index=0,
                   observed_inventory=carried, plan=gather.to_dict())
    if change == 'wrong_site':
        receipt['plan']['id'] += '-other'
    record['history'] = [] if change == 'missing' else [receipt]
    if change != 'removed':
        d = record['planning_diagnostics']
        for field in ('generated_plan_ids', 'eligible_plan_ids', 'deferred_plan_ids'):
            d[field][0] += f':remainder-quantity:{gather.steps[0].threshold - carried}'
    assert _ordinary_frontier_matches(record, plan, {}, {}, {}, None) == (change == 'valid')


@pytest.mark.parametrize('change', ['both', 'extra', 'order', 'boolean', 'float'])
def test_deferral_requires_rebuilt_schedule(bill_deferral, change):
    from test_bill_craft_defer import context, frontier

    record, plan = bill_deferral
    state, data, plans = frontier()
    before = context(state, data, plans)['candidate_evidence']
    evidence = record['planning_diagnostics']['candidate_evidence']
    if change in ('both', 'extra'):
        evidence[plans[0].id] = before[plans[0].id]
    if change in ('both', 'order'):
        evidence[plan['id']] = before[plan['id']]
    if change in ('boolean', 'float'):
        evidence[plan['id']]['compiler_order'] = False if change == 'boolean' else 0.0
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)


@pytest.mark.parametrize('item, amount, demands, valid', [
    ('lab', 1, {'lab': 41}, False),
    ('lab', 1, {'lab': 40, 'science': 40}, True),
    ('lab', 1, {'lab': 1, 'coal': 41}, False),
    ('lab', 1, {'lab': 1, 'science': -1}, False),
    ('lab', 1, {'lab': 1, 'science': True}, False),
    ('lab', 1, {'lab': 1, 'science': 1.0}, False),
    ('lab', 1, {'lab': 1, **{str(i): 1 for i in range(9)}}, False),
    ('lab', 60, {'lab': 60}, True),
    ('lab', 60, {'lab': 61}, False),
    ('coal', 1, {'coal': 50}, True),
    ('coal', 1, {'coal': 51}, False),
])
def test_bill_deferral_horizon_limits(bill_deferral, item, amount, demands, valid):
    record, plan = bill_deferral
    row = record['planning_diagnostics']['candidate_evidence'][plan['id']]
    record['state']['factory'].update(research='study', research_progress=0.5)
    local = plan['materials']['local_objective']
    local.update(item=item, inventory_target=amount)
    row['local_target'] = deepcopy(local)
    plan['materials']['shared_bill_craft'].update(local_target_item=item, local_target_amount=amount)
    row['shared_bill_craft'].update(local_target_item=item, bounded_workload_demands=demands)
    record['planning_diagnostics']['candidate_frontier'][0]['sha256'] = fingerprint(plan)
    assert _ordinary_frontier_matches(record, plan, {}, {}, {}, None) == valid


def test_remainder_uses_checkpoint_history_before_commit(ordinary_frontier, bill_deferral):
    from test_bill_craft_defer import frontier

    initial, _, final = deepcopy(ordinary_frontier)
    record, plan = bill_deferral
    state, _, (gather, _) = frontier()
    initial['session_id'] = state.session_id
    initial['solid_funding'] = None
    record['state']['inventory']['iron-ore'] = 1
    receipt = dict(kind='gather_partial_progress', session_id=state.session_id,
                   tick=state.tick, started_tick=0, attempt_id='partial', step_index=0,
                   observed_inventory=1, plan=gather.to_dict())
    d = record['planning_diagnostics']
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'deferred_plan_ids'):
        d[field][0] += ':remainder-quantity:3'
    commit = dict(kind='plan_committed', plan=plan['id'], definition=plan,
                  source='jev', tick=state.tick)
    # Isolate the frontier verdict from the unrelated synthetic dispatch.
    older = [dict(kind='observation', tick=i) for i in range(8)]
    initial['history'] = [receipt, *older]
    record['history'] = [*older[-7:], commit]
    issue = 'solid_funding_ordinary_frontier_unproven'
    assert issue not in funding_history_issues(initial, [record], final)
    initial['history'] = older
    record['history'] = [*older[-6:], commit, receipt]
    assert issue in funding_history_issues(initial, [record], final)
    record['history'] = [*older[-6:], receipt, commit]
    issues = funding_history_issues(initial, [record], final)
    assert issue in issues
    assert 'solid_funding_partial_gather_unreconciled' in issues


@pytest.fixture(scope='module', params=['commit', 'background_completion', 'kit_release'])
def deferral_capture(tmp_path_factory, request):
    return _capture_deferral(tmp_path_factory.mktemp('deferral'), request.param)


def _capture_deferral(tmp_path, mode, *, unplaced=False):
    import test_bill_craft_defer as bill
    from jev_factorio.operational_safety import StoragePressure
    from test_hierarchical import CountingModel
    from test_solid_funding_background_terminal import background_loop

    target = 'rocket_launch' if mode == 'deadline' else 'automation_science'
    loop, backend = background_loop(tmp_path, target=target)
    if mode == 'deadline':
        from test_capital_investments import scenario, offer, capital

        catalog, world = scenario()
        spec = offer(catalog, world).materials[capital.MARKER]['spec']
        backend.state.tick = 4 * spec['investment_ticks']
    if mode == 'background_completion':
        assert loop.step()['background_job']
    previous_state = backend.observe().for_jev()
    if mode == 'background_completion':
        backend.complete()
    elif mode == 'kit_release':
        from jev_factorio.planning import solid_funding
        from solid_routes_fixtures import row

        # The observer releases the old layout before compiling new candidates.
        previous = dict(row(backend.state), layout='previous-layout')
        previous_state['factory']['solid_routes']['routes'][previous['route']] = previous
        catalog = loop.memory.solid_funding_catalogs[solid_funding.project_key(previous)]
        loop.memory.solid_funding = solid_funding.start(previous, catalog, backend.state.tick)
    # Compile the bill at the observation tick, preserving the native job evidence.
    snapshot = bill.snapshot
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bill, 'snapshot', lambda **kw: snapshot(tick=backend.state.tick, **kw))
        state, data, (gather, craft) = bill.frontier()
    backend.state.inventory.update(state.inventory)
    backend.state.inventory['iron-ore'] = 1
    backend.state.nearby_resources = state.nearby_resources
    backend.state.factory['fair_resource_targets'] = state.factory['fair_resource_targets']
    backend.state.factory['entities'].update(state.factory['entities'])
    loop.catalog = data
    loop.policy, loop.jev = 'jev', CountingModel()
    if mode == 'persistent':
        from test_blocked_persistence import SOURCE
        loop.persist_recoverable_blocks = True
        loop.provenance = {'code_revision': SOURCE}
    loop._refresh_goals = lambda observation: None
    step = replace(gather.steps[0], parameters={'resource': 'iron-ore', 'quantity': 3})
    remaining = replace(gather, steps=(step,))

    def candidates(observation):
        return [loop._gather_remainder_plan(remaining, observation), craft], ''

    if mode == 'deadline':
        # Leave the real capital frontier between compilation and scheduling.
        name = spec['machine']
        data.recipes[name] = catalog.recipes[name]
        data.machines[name] = catalog.machines[name]
        if unplaced:
            spec.update(recipe='electronic-circuit', item='electronic-circuit', role='recipe:electronic-circuit')
        spec['catalog_sha256'] = capital.catalog_digest(data, spec['recipe'], name)
        spec['key'] = capital.key_for(spec)
        machine = backend.state.factory['entities'].get(spec['role'], {})
        loop.memory.capital_investment = dict(spec=spec, stage='kit' if unplaced else 'verify',
            started_tick=0, deadline_tick=backend.state.tick, unit_number=machine.get('unit_number'),
            products_baseline=machine.get('products_finished'))
        loop._compile_candidates = candidates
    elif mode != 'persistent':
        loop._work_candidates = candidates

    def stop_before_dispatch(*args):
        raise StoragePressure()

    backend.execute = stop_before_dispatch
    receipt = dict(kind='gather_partial_progress', session_id=state.session_id,
                   tick=0, started_tick=0, attempt_id='partial', step_index=0,
                   observed_inventory=1, plan=gather.to_dict())
    older = [dict(kind='observation', n=i) for i in range(63 - len(loop.memory.history))]
    # A prior recovery still visible in the record must not block a new deferral.
    older[-1] = dict(kind='blocked_decision_reevaluation_consumed', tick=0)
    loop.memory.history = [receipt, *older, *loop.memory.history]
    initial = asdict(loop.memory)
    if mode == 'persistent':
        from jev_factorio.controller import HierarchicalLoop
        from jev_factorio.background import BackgroundWorkLoop

        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setattr(HierarchicalLoop, '_compile_candidates', lambda self, observation: candidates(observation))
            loop._compile_candidates = lambda observation: BackgroundWorkLoop._compile_candidates(loop, observation)
            record = loop.step()
            assert record['planning_diagnostics']['background_gather_boundary'] == 'ordinary'
    else:
        record = loop.step()
    final = asdict(loop.memory)
    d = record['planning_diagnostics']
    expected = gather.id + ':remainder-quantity:3' if mode in {'commit', 'persistent', 'deadline'} else gather.id
    assert d['deferred_plan_ids'] == [expected]
    assert receipt not in final['history']
    assert not funding_history_issues(initial, [record], final)
    return initial, record, final, gather.id, previous_state


def test_running_persistent_selection_can_defer_gather(tmp_path):
    initial, record, final, _, _ = _capture_deferral(tmp_path, 'persistent')
    assert initial['status'] == record['status'] == 'running'
    assert record['policy'] == 'jev' and record['model_call']
    attempt = final['blocked_recovery']['attempts'][-1]
    assert attempt['outcome'] == 'selected'
    events = record['history']
    request = next(i for i, e in enumerate(events)
                   if e['kind'] == 'blocked_recovery_attempt'
                   and e.get('decision_input_sha256') == attempt['decision_input_sha256'])
    assert events[request + 1]['kind'] == 'plan_committed'
    assert events[request + 1]['plan'] == record['decision']['plan_id']


def test_remainder_eviction_at_compilation(deferral_capture):
    initial, record, final, base, _ = deepcopy(deferral_capture)
    d = record['planning_diagnostics']
    wrong = base + ':remainder-quantity:3' if d['deferred_plan_ids'] == [base] else base
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'deferred_plan_ids'):
        d[field][0] = wrong
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('blocked', ['checkpoint', 'previous_record', 'legacy_capability_block_resumed',
                                     'blocked_decision_reevaluation_consumed'])
def test_bill_deferral_requires_running_at_selection(deferral_capture, blocked):
    initial, record, final, _, previous_state = deepcopy(deferral_capture)
    assert record['status'] == 'running'
    rows = [record]
    if blocked == 'checkpoint':
        initial['status'] = 'blocked'
    elif blocked == 'previous_record':
        # No foreground work was selected in the preceding observation.
        rows.insert(0, dict(status='blocked', action='observe', verified=False,
            state=previous_state, after_state=previous_state, pending=None,
            solid_funding_schema=1, solid_funding=initial['solid_funding'], failure_budgets=initial['failures'],
            history=initial['history'][-8:], attempt_outcomes=initial['attempt_outcomes'][-8:],
            background_job=initial['background_job'], background_attempt=initial['background_attempt']))
    else:
        commit = next(i for i, e in enumerate(final['history']) if e['kind'] == 'plan_committed'
                      and e['plan'] == record['decision']['plan_id'])
        final['history'].insert(commit, dict(kind=blocked, tick=record['tick']))
        final['history'] = final['history'][-64:]
        record['history'] = final['history'][-8:]
    assert funding_history_issues(initial, rows, final) == ['solid_funding_ordinary_frontier_unproven']


def test_unproven_completion_cannot_evict_a_partial_receipt(deferral_capture):
    initial, record, final, base, _ = deepcopy(deferral_capture)
    if initial['background_job']:
        # A first-observation completion must precede the new commit.
        events = final['history']
        index = next(i for i, e in enumerate(events) if e['kind'] == 'background_job_completed')
        events.insert(index + 1, events.pop(index))
        wrong = base + ':remainder-quantity:3'
    else:
        # No job was admitted. An invented completion cannot evict a receipt.
        events = final['history']
        index = next(i for i, e in enumerate(events) if e['kind'] == 'plan_committed')
        events.insert(index, dict(kind='background_job_completed', tick=record['tick']))
        final['history'] = events[-64:]
        wrong = base
    record['history'] = final['history'][-8:]
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'deferred_plan_ids'):
        record['planning_diagnostics'][field][0] = wrong
    assert 'solid_funding_background_completion_unproven' in funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('enabled', [False, True])
def test_partial_gather_replays_with_and_without_science_policy(tmp_path, enabled):
    from jev_factorio.telemetry import make_attempt
    from test_bill_craft_defer import frontier
    from test_solid_investment import make_loop

    loop, backend = make_loop(tmp_path, enabled=enabled)
    loop._observe()
    _, _, (gather, _) = frontier()
    memory = loop.memory
    memory.active_plan = gather.to_dict()
    memory.pending = dict(action='factory_gather', dispatch='ambiguous', started_tick=memory.last_tick, polls=0)
    memory.attempt = make_attempt(memory.session_id, loop.target, memory.active_plan, 0,
                                  memory.pending, process_id=loop._process_id)
    memory.reservations = {gather.id: {}}
    assert loop.step()['pending']['polls'] == 1
    initial = asdict(memory)
    backend.state.inventory['iron-ore'] = 1
    record = loop.step()
    final = asdict(memory)
    assert record['solid_funding_schema'] == 1 and record['solid_science_policy'] is enabled
    assert record['action'] == 'reconcile'
    assert record['history'][-2]['kind'] == 'gather_partial_progress'
    assert not funding_history_issues(initial, [record], final)
    if enabled:
        record['after_state']['inventory']['iron-ore'] = 2
        assert 'solid_funding_ordinary_failure_unproven' in funding_history_issues(initial, [record], final)
        record['after_state']['inventory']['iron-ore'] = 1
        record['failure_budgets'].clear()
        assert 'solid_funding_ordinary_failure_unproven' in funding_history_issues(initial, [record], final)


def test_new_partial_receipt_requires_pending_gather_reconciliation(bill_deferral):
    from test_bill_craft_defer import frontier
    from jev_factorio.solid_funding_evidence import _partial_gather_reconciled

    state, _, (gather, _) = frontier()
    record, _ = bill_deferral
    record['action'] = 'reconcile'
    record['state']['inventory']['iron-ore'] = 1
    record['after_state'] = deepcopy(record['state'])
    plan = gather.to_dict()
    pending = {'dispatch': 'ambiguous', 'polls': 1, 'started_tick': 0, 'action': 'factory_gather'}
    from jev_factorio.telemetry import make_attempt
    attempt = make_attempt(state.session_id, 'rocket_launch', plan, 0, pending)
    receipt = dict(kind='gather_partial_progress', session_id=state.session_id,
                   tick=state.tick, started_tick=0, attempt_id=attempt['id'], step_index=0,
                   observed_inventory=1, plan=plan)
    failure = dict(kind='plan_failed', plan=gather.id, tick=state.tick)
    fresh = [receipt, failure]
    assert _partial_gather_reconciled(receipt, record, fresh, plan, 0, pending, attempt)
    for changed in ({**pending, 'polls': 0}, {**pending, 'dispatch': 'returned'}):
        assert not _partial_gather_reconciled(receipt, record, fresh, plan, 0, changed, attempt)
    assert not _partial_gather_reconciled(receipt, record, [receipt], plan, 0, pending, attempt)
    assert not _partial_gather_reconciled(receipt, record, fresh, plan, 0, pending, {**attempt, 'id': 'other'})
    assert not _partial_gather_reconciled(receipt, record, [*fresh, {'kind': 'plan_committed'}],
                                          plan, 0, pending, attempt)


@pytest.mark.parametrize('selected', [True, False])
@pytest.mark.parametrize('resource', ['iron-ore', 'coal'])
def test_ranked_remainder_requires_matching_progress(bill_deferral, selected, resource):
    from test_bill_craft_defer import frontier
    from jev_factorio.planning.factory import FactoryPlanner

    record, craft = bill_deferral
    state, data, (gather, _) = frontier()
    identity = FactoryPlanner(data, state, gather.goal)._fair_resource_identity(resource, 4)
    assert identity
    step = replace(gather.steps[0], item=resource, threshold=4,
                   parameters={'resource': resource, 'quantity': 4})
    base = replace(gather, id='factory:factory_gather:' + identity, steps=(step,),
                   materials={'fuel_service': resource == 'coal'})
    record['state']['inventory'][resource] = 1
    remainder = replace(base, id=base.id + ':remainder-quantity:3', steps=(
        replace(step, parameters={'resource': resource, 'quantity': 3}),))
    definition = remainder.to_dict() if selected else craft
    d = record['planning_diagnostics']
    ids = [remainder.id, craft['id']]
    d.update(generated_plan_ids=ids, eligible_plan_ids=ids, ranked_plan_ids=ids,
             deferred_plan_ids=[], defer_reason=None,
             candidate_frontier=[dict(id=remainder.id, sha256=fingerprint(remainder.to_dict())),
                                 *d['candidate_frontier']])
    budgets = {base.id: 2}
    record['history'] = []
    assert not _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)
    record['history'] = [dict(kind='gather_partial_progress', session_id=state.session_id,
        tick=state.tick, started_tick=0, attempt_id='partial', step_index=0,
        observed_inventory=1, plan=base.to_dict())]
    assert _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)
    record['history'][0]['plan']['id'] += '-other'
    assert not _ordinary_frontier_matches(record, definition, budgets, {}, {}, None)


@pytest.mark.parametrize('part', ['source', 'corridor'])
def test_coal_kit_alternative_requires_construction_budget(bill_deferral, part):
    from test_coal_kit_funding import Backend, TARGETS, coal, funding
    from jev_factorio.planning import solid_funding
    from jev_factorio.planning.coal_supply import source_project

    record, craft = bill_deferral
    state = Backend().state
    record['state'] = state.for_jev()
    kit = funding.project_key(TARGETS)
    d = record['planning_diagnostics']
    ids = [craft['id'], kit]
    d.update(observed_tick=state.tick, generated_plan_ids=ids, eligible_plan_ids=ids,
             deferred_plan_ids=[], defer_reason=None, ranked_plan_ids=ids.copy())
    d['candidate_frontier'].append(dict(id=kit, sha256='a' * 64))
    stub = dict(source={'role': coal.role('beta', 'chest')},
                target=coal.sources(state)['beta']['target'], item='coal')
    key = (source_project('alpha', 'chest') if part == 'source'
           else solid_funding.project_key(stub) + ':send')
    assert _ordinary_frontier_matches(record, craft, {key: 1}, {}, {}, None)
    assert not _ordinary_frontier_matches(record, craft, {key: 2}, {}, {}, None)
    d['candidate_frontier'].pop()
    d['ranked_plan_ids'].pop()
    assert not _ordinary_frontier_matches(record, craft, {key: 2}, {}, {}, None)


@pytest.mark.parametrize('part', ['receive', 'send', f'belt:{MAX_BELTS}'])
def test_solid_rejection_covers_construction_count(ordinary_frontier, part):
    initial, record, final = deepcopy(ordinary_frontier)
    project = 'solid-project:' + 'a' * 64
    kit = project + ':kit'
    d = record['planning_diagnostics']
    d['generated_plan_ids'][-1] = kit
    rejection = d['failure_budget_rejections'][0]
    rejection.update(plan_id=kit, failures=2)
    for counts in (initial['failures'], record['failure_budgets'], final['failures']):
        counts[kit] = 2
        counts[project + ':' + part] = 3
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)
    rejection['failures'] = 3
    assert not funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('position', [None, [0], [True, 0], {'x': 0}])
def test_deferral_requires_known_travel_origin(bill_deferral, position):
    record, craft = bill_deferral
    record['state']['player_position'] = position
    assert not _ordinary_frontier_matches(record, craft, {}, {}, {}, None)


@pytest.mark.parametrize('early', [True, False])
def test_capital_completion_at_compilation(tmp_path, early):
    from test_capital_investments import scenario, offer, capital

    initial, record, final, base, _ = _capture_deferral(tmp_path, 'commit')
    spec = offer(*scenario()).materials[capital.MARKER]['spec']
    machine = record['state']['factory']['entities'][spec['role']]
    initial['capital_investment'] = dict(spec=spec, stage='verify', started_tick=0,
        deadline_tick=7200, unit_number=machine['unit_number'], products_baseline=1)
    machine['products_finished'] = 2 if early else 1
    record['after_state']['factory']['entities'][spec['role']]['products_finished'] = 2
    event = dict(kind='capital_completed', key=spec['key'], tick=record['state']['tick'],
                 unit_number=machine['unit_number'], recipe=spec['recipe'], products_finished=2,
                 output=machine['output'][spec['item']])
    events = final['history']
    index = next(i for i, e in enumerate(events) if e['kind'] == 'plan_committed')
    events.insert(index if early else index + 1, event)
    final['history'] = events[-64:]
    record['history'] = final['history'][-8:]
    d = record['planning_diagnostics']
    if early:
        for field in ('generated_plan_ids', 'eligible_plan_ids', 'deferred_plan_ids'):
            d[field][0] = base
    else:
        # With capital still locked at selection the gather cannot be deferred.
        assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)
        d.update(deferred_plan_ids=[], defer_reason=None)
        d['ranked_plan_ids'].append(d['eligible_plan_ids'][0])
        d['candidate_frontier'].append(dict(id=d['eligible_plan_ids'][0], sha256='a' * 64))
    assert not funding_history_issues(initial, [record], final)
    if early:
        machine['products_finished'] = 1
        issue = 'solid_funding_capital_completion_unproven'
        assert issue in funding_history_issues(initial, [record], final)
        machine['products_finished'] = 2
        event['unit_number'] += 1
        assert issue in funding_history_issues(initial, [record], final)


def test_capital_continuation_keeps_original_gather_budget(tmp_path):
    from jev_factorio.planning import capital
    from test_capital_investments import MACHINE, offer, scenario, wait
    from test_factory import recipe, snapshot
    from test_solid_funding_background_terminal import background_loop

    catalog, world = scenario()
    spec = offer(catalog, world).materials[capital.MARKER]['spec']
    catalog.recipes[MACHINE] = recipe(MACHINE, {'stone': 4})
    catalog.recipes['electronic-circuit'] = recipe('electronic-circuit', {'iron-plate': 1})
    spec.update(item='electronic-circuit', recipe='electronic-circuit', role='recipe:electronic-circuit')
    spec['catalog_sha256'] = capital.catalog_digest(catalog, spec['recipe'], MACHINE)
    spec['key'] = capital.key_for(spec)
    loop, backend = background_loop(tmp_path, target='rocket_launch')
    loop.catalog = catalog
    loop._compile_candidates = lambda state: ([wait(catalog, state)], '')
    backend.state.nearby_resources['stone'] = 4
    backend.state.factory['fair_resource_targets']['stone'] = snapshot().factory['fair_resource_targets']['stone']
    loop.memory.capital_investment = dict(spec=spec, stage='kit', started_tick=0, deadline_tick=7200,
                                         unit_number=None, products_baseline=None)
    execute = backend.execute

    def lose_ack(action, parameters):
        assert (action, parameters) == ('factory_gather', {'resource': 'stone', 'quantity': 4})
        raise TimeoutError()

    initial = asdict(loop.memory)
    backend.execute = lose_ack
    rows = [loop.step(), loop.step()]
    backend.state.inventory['stone'] = 1
    rows.append(loop.step())
    receipt = rows[-1]['history'][-2]
    assert receipt['kind'] == 'gather_partial_progress'
    key = receipt['plan']['id']
    assert rows[-1]['failure_budgets'][key] == 1
    backend.execute = execute
    rows.append(loop.step())
    assert rows[-1]['decision']['plan_id'] == key
    assert backend.calls[-1] == ('factory_gather', {'resource': 'stone', 'quantity': 3})
    final = asdict(loop.memory)
    assert not funding_history_issues(initial, rows, final)
    record = rows[-1]
    diagnostics = record['planning_diagnostics']
    definition = next(e['definition'] for e in reversed(record['history']) if e['kind'] == 'plan_committed')
    investment = initial['capital_investment']
    assert diagnostics['capital_frontier_gather']['id'] == key
    assert not _ordinary_frontier_matches(record, definition, {key: 2}, {}, {}, None,
                                          capital_at_selection=investment)
    marker = diagnostics['capital_frontier_gather']['investment']
    marker['stage'] = 'supply'
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, rows, final)
    marker['stage'] = 'kit'
    site = record['state']['factory']['fair_resource_targets']['stone']
    site['position']['x'] += 1
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, rows, final)


@pytest.mark.parametrize('failures', [1, 2])
def test_ordinary_gather_recompiled_after_rejected_capital_keeps_base_budget(monkeypatch, failures):
    from jev_factorio.planning import capital
    from jev_factorio.planning.ready_work import ReadyWorkPlanner
    from test_capital_investments import Backend, make_loop, offer, scenario

    catalog, state = scenario()
    stale = offer(catalog, state)
    state.factory['research'] = ''
    loop = make_loop(Backend(catalog, state), primary=lambda _: stale)
    spec = stale.materials[capital.MARKER]['spec']
    loop.memory.failures[spec['key']] = 2
    original = ReadyWorkPlanner(catalog, state, loop.target)._need('stone', 4)
    loop.memory.event('gather_partial_progress', session_id=state.session_id, plan=original.to_dict(),
                      step_index=0, observed_inventory=1, tick=state.tick, started_tick=1,
                      attempt_id='partial')
    loop.memory.failures[original.id] = failures
    state.inventory['stone'] = 1
    remaining = ReadyWorkPlanner(catalog, state, loop.target)._need('stone', 4)
    monkeypatch.setattr(ReadyWorkPlanner, 'candidates', lambda self: [remaining])

    plans, _ = loop._work_candidates(state)
    assert [plan.id for plan in plans] == ([original.id] if failures == 1 else [])


def test_recompiled_gather_replay_current_and_legacy(tmp_path, monkeypatch):
    from jev_factorio.planning import capital
    from jev_factorio.planning.ready_work import ReadyWorkPlanner
    from test_capital_investments import offer, scenario
    from test_factory import snapshot
    from test_solid_funding_background_terminal import background_loop

    catalog, world = scenario()
    stale = offer(catalog, world)
    loop, backend = background_loop(tmp_path, target='rocket_launch')
    loop.catalog = catalog
    backend.state.factory['research'] = ''
    backend.state.nearby_resources['stone'] = 4
    backend.state.factory['fair_resource_targets']['stone'] = snapshot().factory['fair_resource_targets']['stone']
    base = ReadyWorkPlanner(catalog, backend.state, loop.target)._need('stone', 4)
    loop.memory.event('gather_partial_progress', session_id=backend.state.session_id, plan=base.to_dict(),
                      step_index=0, observed_inventory=1, tick=backend.state.tick, started_tick=1,
                      attempt_id='partial')
    loop.memory.failures.update({base.id: 1, stale.materials[capital.MARKER]['spec']['key']: 2})
    backend.state.inventory['stone'] = 1
    remaining = ReadyWorkPlanner(catalog, backend.state, loop.target)._need('stone', 4)
    monkeypatch.setattr(ReadyWorkPlanner, 'candidates', lambda self: [remaining])
    loop._compile_candidates = lambda state: ([stale], '')
    initial = asdict(loop.memory)
    record = loop.step()
    final = asdict(loop.memory)
    assert record['decision']['plan_id'] == base.id
    d = record['planning_diagnostics']
    assert d['capital_recompiled_gather_ids'] == [base.id]
    assert not funding_history_issues(initial, [record], final)
    definition = next(e['definition'] for e in record['history'] if e['kind'] == 'plan_committed')
    assert not _ordinary_frontier_matches(record, definition, {base.id: 2}, {}, {}, None)
    del d['capital_recompiled_gather_ids']
    assert funding_history_issues(initial, [record], final)
    d['schema'] = 1
    assert not funding_history_issues(initial, [record], final)
    record['state']['factory']['fair_resource_targets']['stone']['position']['x'] += 1
    assert funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('schema', [1, 2])
def test_recompiled_unselected_gather_without_receipt_binds_site(tmp_path, monkeypatch, schema):
    from jev_factorio.planning import capital
    from jev_factorio.planning.ready_work import ReadyWorkPlanner
    from test_capital_investments import offer, scenario
    from test_factory import snapshot
    from test_solid_funding_background_terminal import background_loop

    catalog, world = scenario()
    stale = offer(catalog, world)
    loop, backend = background_loop(tmp_path, target='rocket_launch')
    loop.catalog = catalog
    backend.state.factory['research'] = ''
    backend.state.nearby_resources['stone'] = 4
    backend.state.factory['fair_resource_targets']['stone'] = snapshot().factory['fair_resource_targets']['stone']
    gather = ReadyWorkPlanner(catalog, backend.state, loop.target)._need('stone', 4)
    craft = Plan('ordinary-gears', 'rocket_launch', 'Ordinary production', (
        Step('factory_craft', 'inventory', 'iron-gear-wheel', 1,
             costs={'iron-plate': 2}, parameters={'recipe': 'iron-gear-wheel', 'batches': 1}),))
    loop.memory.failures[stale.materials[capital.MARKER]['spec']['key']] = 2
    monkeypatch.setattr(ReadyWorkPlanner, 'candidates', lambda self: [gather, craft])
    loop._compile_candidates = lambda state: ([stale], '')
    loop._fallback_plan = lambda plans: next(p for p in plans if p.id == craft.id)
    initial = asdict(loop.memory)
    record = loop.step()
    final = asdict(loop.memory)
    d = record['planning_diagnostics']
    assert record['decision']['plan_id'] == craft.id
    assert d['capital_recompiled_gather_ids'] == [gather.id]
    assert not any(e['kind'] == 'gather_partial_progress' for e in record['history'])
    if schema == 1:
        d['schema'] = 1
        del d['capital_recompiled_gather_ids']
    assert not funding_history_issues(initial, [record], final)

    # The observed site changed while the alternative's captured ID did not.
    record['state']['factory']['fair_resource_targets']['stone']['position']['x'] += 1
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('mode', ['running', 'complete_on_dispatch', 'research_wait', 'research_probe'])
@pytest.mark.parametrize('capture', ['current', 'missing_source', 'source_drift', 'unpinned_v2', 'legacy_v1'])
def test_background_partial_gather_identity(tmp_path, monkeypatch, mode, capture):
    from jev_factorio.background import BackgroundWorkLoop
    from test_factory import machine
    from test_solid_funding_background_terminal import background_loop

    loop, backend = background_loop(tmp_path, target='rocket_launch')
    research_wait = mode in {'research_wait', 'research_probe'}
    legacy = capture == 'legacy_v1'
    if capture in ('current', 'source_drift'):
        from test_background_gather_settlement import SOURCE
        loop.provenance = {'code_revision': deepcopy(SOURCE)}
    elif capture == 'unpinned_v2':
        # Reproduce the old compiler only in the historical replay fixture.
        from jev_factorio.planning.background_work import independent_candidates
        def historical_candidates(state, job):
            plans = independent_candidates(loop.memory.active_goal, state, loop.catalog, job, loop.planner_type)
            resolved = (loop._gather_remainder_plan(plan, state) for plan in plans)
            return [plan for plan in resolved if loop._plan_failure_count(plan) < 2]
        loop._independent_candidates = historical_candidates
    if research_wait:
        from jev_factorio.controller import HierarchicalLoop
        wait = Plan('wait', 'rocket_launch', 'Wait for research', (
            Step('factory_wait', 'research_progress', 'study', 1),))
        monkeypatch.setattr(HierarchicalLoop, '_compile_candidates', lambda *_: ([wait], ''))
        if mode == 'research_probe':
            # Probes have no prefetch description. Use their captured compiler origin.
            loop._fallback_plan = lambda plans: next(p for p in plans if ':target:40:' in p.id)
    else:
        assert loop.step()['background_job']
    factory = backend.state.factory
    factory.update(research='study', research_progress=0.0)
    factory['entities']['utility:lab'] = machine('lab', input={'logistic-science-pack': 2})
    loop._compile_candidates = lambda state: BackgroundWorkLoop._compile_candidates(loop, state)
    execute = backend.execute

    def lose_ack(action, parameters):
        assert action == 'factory_gather'
        raise TimeoutError()

    initial = asdict(loop.memory)
    backend.execute = lose_ack
    rows = [loop.step(), loop.step()]
    assert rows[-1]['pending']['polls'] == 1
    backend.state.inventory['copper-ore'] = 1
    rows.append(loop.step())
    receipt = rows[-1]['history'][-2]
    assert receipt['kind'] == 'gather_partial_progress'
    base = receipt['plan']['id']
    assert rows[-1]['failure_budgets'][base] == 1

    def finish_gather(action, parameters):
        if mode == 'complete_on_dispatch':
            backend.complete()
        return execute(action, parameters)

    backend.execute = finish_gather
    if capture == 'source_drift':
        loop.provenance = {'code_revision': {**SOURCE, 'commit': 'd' * 40}}
    checkpoint = asdict(loop.memory)
    rows.append(loop.step())
    record = rows[-1]
    assert (record['background_job'] is None) == (mode != 'running')
    if research_wait:
        assert (':target:18:' if mode == 'research_wait' else ':target:40:') in base
        assert all(row['background_job'] is None for row in rows)
    remainder = base + ':remainder-quantity:' + str(receipt['plan']['steps'][0]['threshold'] - 1)
    scoped = capture in ('current', 'unpinned_v2')
    assert record['decision']['plan_id'] == (remainder if scoped else base)
    final = asdict(loop.memory)
    if capture in ('legacy_v1', 'unpinned_v2'):
        for row in rows:
            row['planning_diagnostics'].pop('background_gather_boundary', None)
        for history in [*rows, checkpoint, final]:
            for event in history.get('history', []):
                if event.get('kind') == 'plan_committed':
                    event.pop('background_gather_boundary', None)
    if legacy:
        for row in rows:
            diagnostics = row['planning_diagnostics']
            if diagnostics:
                diagnostics['schema'] = 1
                if research_wait:
                    diagnostics['independent_research_gather_ids'] = [
                        value for value in diagnostics['generated_plan_ids'] if 'factory:factory_gather:' in value]
    assert not funding_history_issues(initial, rows, final)

    if capture == 'current':
        assert not funding_history_issues(checkpoint, [record], final)
        changed = deepcopy(rows)
        changed[-1]['planning_diagnostics']['background_gather_boundary'] = 'ordinary'
        event = next(event for event in reversed(changed[-1]['history']) if event.get('kind') == 'plan_committed')
        event['background_gather_boundary'] = 'ordinary'
        assert 'solid_funding_final_history_record_mismatch' in funding_history_issues(initial, changed, final)
        for index in (0, 2, 3):
            changed = deepcopy(rows)
            del changed[index]['code_revision']
            assert funding_history_issues(initial, changed, final)
        changed = deepcopy(rows)
        changed[-1]['planning_diagnostics'].pop('background_gather_boundary')
        assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, changed, final)
        changed = deepcopy(rows)
        changed[-1]['planning_diagnostics']['background_gather_boundary'] = 'ordinary'
        assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, changed, final)
        changed = deepcopy(rows)
        event = next(event for event in reversed(changed[-1]['history']) if event.get('kind') == 'plan_committed')
        event.pop('background_gather_boundary')
        assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, changed, final)
        changed = deepcopy(rows)
        event = next(event for event in reversed(changed[-1]['history']) if event.get('kind') == 'plan_committed')
        event['background_gather_boundary'] = 'ordinary'
        assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, changed, final)
        changed = deepcopy(rows)
        changed[1]['attempt']['dispatch_phases']['dispatch']['seconds'] += 1
        assert 'solid_funding_partial_gather_unreconciled' in funding_history_issues(initial, changed, final)
        # Remove the settled witness consistently, so suffix continuity alone
        # cannot account for rejection of the scoped selection.
        before, selection, after = deepcopy((checkpoint, record, final))
        for value in (before, after):
            value['history'] = [e for e in value['history'] if e['kind'] != 'background_gather_settled']
        selection['history'] = after['history'][-8:]
        assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(before, [selection], after)
    if capture == 'unpinned_v2':
        changed = deepcopy(record)
        changed['planning_diagnostics']['background_gather_boundary'] = (
            'research_wait' if research_wait else 'active_job')
        assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(checkpoint, [changed], final)

    if research_wait and legacy:
        diagnostics = record['planning_diagnostics']
        ids = diagnostics.pop('independent_research_gather_ids')
        assert base in ids
        if mode == 'research_wait':
            # The selected prefetch also identifies the earlier record format.
            assert not funding_history_issues(initial, rows, final)
        else:
            assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, rows, final)
        diagnostics['independent_research_gather_ids'] = ids
        # A different independent gather cannot be relabelled as a remainder,
        # even if a matching partial receipt would otherwise validate it.
        wrong_other = 'factory:factory_gather:iron-ore:target:40:site:other:remainder-quantity:39'
        for field in ('generated_plan_ids', 'eligible_plan_ids', 'ranked_plan_ids'):
            diagnostics[field].append(wrong_other)
        diagnostics['candidate_frontier'].append(dict(id=wrong_other, sha256='a' * 64))
        with monkeypatch.context() as patch:
            patch.setattr('jev_factorio.solid_funding_evidence._gather_identity_matches', lambda *a, **k: True)
            assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, rows, final)
        for field in ('generated_plan_ids', 'eligible_plan_ids', 'ranked_plan_ids', 'candidate_frontier'):
            diagnostics[field].pop()
        record['state']['factory']['research'] = ''
        assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, rows, final)
        record['state']['factory']['research'] = 'study'

    # A captured frontier cannot use both identities for the same gather.
    wrong = base if scoped else remainder
    diagnostics = record['planning_diagnostics']
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'ranked_plan_ids'):
        diagnostics[field].append(wrong)
    diagnostics['candidate_frontier'].append(dict(id=wrong, sha256='a' * 64))
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, rows, final)


@pytest.fixture(scope='module')
def deadline_capture(tmp_path_factory):
    return _capture_deferral(tmp_path_factory.mktemp('deadline'), 'deadline')


def test_capital_deadline_at_selection(deadline_capture):
    initial, record, final, base, _ = deepcopy(deadline_capture)
    investment = initial['capital_investment']
    key = investment['spec']['key']
    events = final['history']
    index = next(i for i, e in enumerate(events) if e['kind'] == 'capital_abandoned')
    assert events[index]['reason'] == 'bounded_investment_deadline'
    assert events[index + 1]['kind'] == 'plan_committed'
    assert record['failure_budgets'][key] == 2
    assert final['capital_investment'] is None

    # Abandonment evicts the partial receipt only after candidates were compiled.
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'deferred_plan_ids'):
        record['planning_diagnostics'][field][0] = base
    assert 'solid_funding_ordinary_frontier_unproven' in funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('change', [
    'premature', 'wrong_tick', 'wrong_reason', 'wrong_key', 'wrong_unit', 'replaced_machine',
    'queue', 'attempt', 'background_step', 'transfer_recovery', 'missing_failure', 'extra_failure',
    'already_exhausted', 'duplicate', 'after_commit', 'counter_regressed', 'completed', 'retained',
])
def test_capital_deadline_requires_idle_observed_expiry(deadline_capture, change):
    initial, record, final, _, _ = deepcopy(deadline_capture)
    investment = initial['capital_investment']
    key = investment['spec']['key']
    events = final['history']
    index = next(i for i, e in enumerate(events) if e['kind'] == 'capital_abandoned')
    event = events[index]
    factory = record['state']['factory']
    if change == 'premature':
        investment['deadline_tick'] += 1
        record['after_state']['tick'] = investment['deadline_tick']
    elif change == 'wrong_tick':
        event['tick'] -= 1
    elif change == 'wrong_reason':
        event['reason'] = 'step_failure_budget'
    elif change == 'wrong_key':
        event['key'] += '-other'
    elif change == 'wrong_unit':
        event['unit_number'] += 1
    elif change == 'replaced_machine':
        factory['entities'][investment['spec']['role']]['unit_number'] += 1
    elif change == 'counter_regressed':
        investment['products_baseline'] += 1
    elif change == 'completed':
        factory['entities'][investment['spec']['role']]['products_finished'] += 1
    elif change == 'retained':
        record['capital_investment'] = final['capital_investment'] = investment
    elif change == 'queue':
        factory['crafting_queue'] = 1
    elif change in {'attempt', 'background_step', 'transfer_recovery'}:
        initial[change] = {}
    elif change in {'missing_failure', 'extra_failure'}:
        record['failure_budgets'][key] = final['failures'][key] = 1 if change == 'missing_failure' else 3
    elif change == 'already_exhausted':
        initial['failures'][key] = 2
    elif change == 'duplicate':
        events.insert(index, deepcopy(event))
        final['history'] = events[-64:]
    elif change == 'after_commit':
        events[index], events[index + 1] = events[index + 1], event
    record['history'] = events[-8:]
    issues = funding_history_issues(initial, [record], final)
    assert 'solid_funding_ordinary_frontier_unproven' in issues
    if change != 'after_commit':
        assert 'solid_funding_capital_abandonment_unproven' in issues


def test_unplaced_capital_deadline_uses_selection_budget(tmp_path):
    initial, record, final, _, _ = _capture_deferral(tmp_path, 'deadline', unplaced=True)
    assert initial['capital_investment']['unit_number'] is None
    key = initial['capital_investment']['spec']['key']
    diagnostics = record['planning_diagnostics']
    diagnostics['generated_plan_ids'].append(key)
    diagnostics['failure_budget_rejections'].append(
        dict(plan_id=key, reason='plan_failure_budget', failures=2))
    assert not funding_history_issues(initial, [record], final)
    assert key not in initial['failures']


@pytest.mark.parametrize('mode', ['output', 'craft'])
@pytest.mark.parametrize('kit_failures', [0, 1])
def test_selected_coal_kit_counts_ordinary_failures(tmp_path, mode, kit_failures):
    from test_coal_kit_funding import Backend, controller

    loop = controller(Backend(mode), tmp_path, solid_science_policy=True)
    loop._observe()
    initial = asdict(loop.memory)
    record = loop.step()
    final = asdict(loop.memory)
    assert record['verified']
    plan = Plan.from_dict(next(e['definition'] for e in record['history'] if e['kind'] == 'plan_committed'))
    step = plan.steps[0]
    ordinary = f"factory:{step.action}:{step.parameters.get('role', step.parameters.get('recipe'))}"
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets.update({plan.id: kit_failures, ordinary: 1 - kit_failures})
    assert not funding_history_issues(initial, [record], final)
    for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
        budgets[ordinary] += 1
    loop.memory.failures = final['failures']
    assert loop._plan_failure_count(plan) == 2
    assert funding_history_issues(initial, [record], final) == ['solid_funding_ordinary_frontier_unproven']
    # Dispatch independently checks the selected definition even if a later
    # duplicate supplied the frontier budget and was discarded.
    diagnostics = record['planning_diagnostics']
    diagnostics['generated_plan_ids'].append(plan.id)
    diagnostics['eligible_plan_ids'].append(plan.id)
    diagnostics['duplicate_plan_ids'].append(plan.id)
    assert funding_history_issues(initial, [record], final) == ['solid_funding_ordinary_frontier_unproven']


def test_coal_kit_commit_and_continuation(tmp_path):
    from test_coal_kit_funding import Backend, controller

    loop = controller(Backend('craft'), tmp_path, solid_science_policy=True)
    loop._observe()
    initial = asdict(loop.memory)
    rows = [loop.step(), loop.step()]
    final = asdict(loop.memory)
    assert final['coal_funding']['actions'] == 2
    assert not funding_history_issues(initial, rows, final)
    assert funding_history_issues(initial, rows, dict(final, coal_funding=None))
    # Continuing acquisition does not open a second project.
    for history in (rows[0]['history'], rows[1]['history'], final['history']):
        assert history[0]['kind'] == 'coal_kit_committed'
        history[0]['key'] = 'wrong'
    assert 'solid_funding_coal_transition_unproven' in funding_history_issues(initial, rows, final)


@pytest.mark.parametrize('prepared', [False, True])
def test_coal_kit_paid_handoff_requires_matching_bundle(tmp_path, prepared):
    from test_coal_kit_funding import Backend, controller

    backend = Backend()
    loop = controller(backend, tmp_path, solid_science_policy=True)
    loop._observe()
    initial = asdict(loop.memory)
    backend.prepared_once = prepared
    rows = [loop.step(), loop.step()]
    if prepared:
        # The first observation after lost acknowledgement owns the handoff.
        backend.prepared_once = True
        rows.append(loop.step())
    final = asdict(loop.memory)
    assert final['coal_funding'] is None
    # A new route catalog needs a separate baseline, independent of the lock.
    baseline = [] if prepared else ['solid_funding_new_catalog_declaration_unproven']
    assert funding_history_issues(initial, rows, final) == baseline
    for history in (rows[-1]['history'], final['history']):
        next(e for e in history if e['kind'] == 'coal_kit_paid_handoff')['key'] = 'wrong'
    assert 'solid_funding_coal_transition_unproven' in funding_history_issues(initial, rows, final)


def _add_coal_ownership(initial, record, final):
    from test_coal_kit_funding import Backend, TARGETS, funding
    backend = Backend('all')
    state = backend.state
    state.tick = state.factory['solid_routes']['tick'] = state.factory['coal_supply']['tick'] = 0
    plan, _ = funding.candidate(state, backend.data)
    owned = funding.start(plan, state, backend.data)
    epoch = {k: state.factory['coal_supply'][k] for k in ('actor_index', 'surface_index', 'force_index')}
    for checkpoint in (initial, final):
        checkpoint.update(coal_kit_policy=True, coal_targets=TARGETS, coal_funding=deepcopy(owned),
                          coal_epoch=deepcopy(epoch))
    record.update(coal_kit_policy=True, coal_supply=True)
    for observation in (record['state'], record['after_state']):
        factory = observation['factory']
        for name in ('solid_routes', 'coal_supply'):
            factory[name] = dict(deepcopy(state.factory[name]), session_id=observation['session_id'],
                                 tick=observation['tick'])
        factory['entities'].update(state.factory['entities'])
        observation['inventory'].update(owned['held'])
    return owned['key']


def test_retained_coal_kit_blocks_bill_deferral(tmp_path):
    initial, record, final, _, _ = _capture_deferral(tmp_path, 'commit')
    _add_coal_ownership(initial, record, final)
    assert 'coal_funding' not in record
    assert funding_history_issues(initial, [record], final) == ['solid_funding_ordinary_frontier_unproven']
    del initial['coal_funding']
    final['coal_funding'] = None
    assert funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('reason', [
    'kit_deadline', 'kit_action_budget', 'kit_build_failure_budget', 'kit_bundle_changed',
])
def test_coal_release_evicts_receipt_before_bill_deferral(tmp_path, reason):
    from jev_factorio.planning import coal_funding
    from jev_factorio.planning.coal_supply import source_project

    initial, record, final, base, _ = _capture_deferral(tmp_path, 'commit')
    key = _add_coal_ownership(initial, record, final)
    tick = record['state']['tick']
    owned = initial['coal_funding']
    if reason == 'kit_deadline':
        owned['deadline_tick'] = tick
    elif reason == 'kit_action_budget':
        owned['actions'] = coal_funding.MAX_ACTIONS
    elif reason == 'kit_build_failure_budget':
        for budgets in (initial['failures'], record['failure_budgets'], final['failures']):
            budgets[source_project('alpha', 'chest')] = 2
    else:
        for row in owned['bundle'].values():
            row['layout'] = 'previous-layout'
    final['coal_funding'] = None
    final['failures'][key] = record['failure_budgets'][key] = 2
    event = dict(kind='coal_kit_abandoned', key=key, reason=reason, tick=tick)
    history = final['history']
    index = next(i for i, e in enumerate(history) if e['kind'] == 'plan_committed')
    history.insert(index, event)
    final['history'] = history[-64:]
    record['history'] = deepcopy(history[-8:])
    # The first observation, not the subsequent commit, now evicts the receipt.
    d = record['planning_diagnostics']
    for field in ('generated_plan_ids', 'eligible_plan_ids', 'deferred_plan_ids'):
        d[field][d[field].index(base + ':remainder-quantity:3')] = base
    assert not funding_history_issues(initial, [record], final)
    if reason == 'kit_deadline':
        initial['coal_epoch']['actor_index'] += 1
        assert funding_history_issues(initial, [record], final)
        initial['coal_epoch']['actor_index'] -= 1
        owned['deadline_tick'] += 1
    else:
        for events in (record['history'], final['history']):
            next(e for e in events if e['kind'] == 'coal_kit_abandoned')['reason'] = 'kit_deadline'
    assert 'solid_funding_coal_transition_unproven' in funding_history_issues(initial, [record], final)


@pytest.mark.parametrize('early', [True, False])
@pytest.mark.parametrize('dispatch', [True, False])
@pytest.mark.parametrize('cause', ['deadline', 'catalog'])
def test_released_coal_kit_budget_at_selection(tmp_path, early, dispatch, cause):
    from test_coal_kit_funding import Backend, controller
    from test_coal_funding_ownership_composition import advance_past_deadline
    from jev_factorio.operational_safety import StoragePressure

    backend = Backend('craft')
    loop = controller(backend, tmp_path, solid_science_policy=True)
    assert loop.step()['verified']
    kit = next(p for p in loop._compile_candidates(loop._observe())[0] if p.id.startswith('coal-kit:'))
    craft = Plan('ordinary-gears', 'rocket_launch', 'Ordinary production', (
        Step('factory_craft', 'inventory', 'iron-gear-wheel',
             backend.state.inventory.get('iron-gear-wheel', 0) + 1,
             costs={'iron-plate': 2}, parameters={'recipe': 'iron-gear-wheel', 'batches': 1}),))
    initial = asdict(loop.memory)
    loop._work_candidates = lambda snapshot: ([craft, kit], '')
    loop._fallback_plan = lambda plans: craft

    def before_observe():
        if early or loop.memory.active_plan:
            if cause == 'deadline':
                advance_past_deadline(backend, initial['coal_funding'])
            else:
                loop.catalog = replace(loop.catalog, version='2.0.99')

    def execute(action, parameters):
        if not dispatch:
            raise StoragePressure()
        assert action == 'factory_craft' and parameters['recipe'] == 'iron-gear-wheel'
        backend.state.inventory['iron-plate'] -= 2
        backend.state.inventory['iron-gear-wheel'] = craft.steps[0].threshold
        backend.advance()
        return 'crafted'

    backend.before_observe = before_observe
    backend.execute = execute
    record = loop.step()
    final = asdict(loop.memory)
    assert record['verified'] is dispatch
    assert final['coal_funding'] is None
    assert record['failure_budgets'] == {kit.id: 2}
    assert not funding_history_issues(initial, [record], final)
    d = record['planning_diagnostics']
    if early:
        assert d['failure_budget_rejections'][0]['plan_id'] == kit.id
        d['failure_budget_rejections'].clear()
        d['eligible_plan_ids'].append(kit.id)
        d['ranked_plan_ids'].append(kit.id)
        d['candidate_frontier'].append(dict(id=kit.id, sha256=fingerprint(kit.to_dict())))
        assert funding_history_issues(initial, [record], final) == ['solid_funding_ordinary_frontier_unproven']
    else:
        assert kit.id in d['eligible_plan_ids']
    history = final['history']
    release = next(i for i, e in enumerate(history) if e['kind'] == 'coal_kit_abandoned')
    commit = next(i for i, e in enumerate(history) if e.get('plan') == craft.id and e['kind'] == 'plan_committed')
    history[release], history[commit] = history[commit], history[release]
    record['history'] = history[-8:]
    assert 'solid_funding_coal_transition_unproven' in funding_history_issues(initial, [record], final)


def test_pending_coal_kit_defers_expiry_until_reconciled(tmp_path):
    from test_coal_kit_funding import Backend, controller
    from test_coal_funding_ownership_composition import advance_past_deadline

    backend = Backend()
    backend.lose_kit_ack = True
    loop = controller(backend, tmp_path, solid_science_policy=True)
    loop._observe()
    initial = asdict(loop.memory)
    rows = [loop.step()]
    assert loop.memory.pending
    advance_past_deadline(backend, loop.memory.coal_funding)
    rows.append(loop.step())
    assert rows[-1]['verified'] and loop.memory.coal_funding
    rows.append(loop.step())
    final = asdict(loop.memory)
    assert final['coal_funding'] is None
    assert not funding_history_issues(initial, rows, final)
    release = rows[-1]['history'][-1]
    assert release['kind'] == 'coal_kit_abandoned'
    rows[-2]['history'].append(release)
    rows[-2]['failure_budgets'] = rows[-1]['failure_budgets']
    assert 'solid_funding_coal_transition_unproven' in funding_history_issues(initial, rows, final)


@pytest.mark.parametrize('cause', ['deadline', 'catalog'])
def test_selected_coal_kit_released_before_dispatch(tmp_path, cause):
    from test_coal_kit_funding import Backend, controller
    from test_coal_funding_ownership_composition import advance_past_deadline

    backend = Backend()
    loop = controller(backend, tmp_path, solid_science_policy=True)
    loop._observe()
    initial = asdict(loop.memory)

    def expire_on_next_observation():
        if loop.memory.coal_funding:
            if cause == 'deadline':
                advance_past_deadline(backend, loop.memory.coal_funding)
            else:
                loop.catalog = replace(loop.catalog, version='2.0.99')

    backend.before_observe = expire_on_next_observation
    row = loop.step()
    final = asdict(loop.memory)
    key = row['decision']['plan_id']
    assert [e['kind'] for e in row['history'][-2:]] == ['coal_kit_abandoned', 'plan_failed']
    assert final['failures'][key] == 3 and final['coal_funding'] is None
    assert not funding_history_issues(initial, [row], final)
    row['failure_budgets'][key] = final['failures'][key] = 2
    assert 'solid_funding_coal_transition_unproven' in funding_history_issues(initial, [row], final)


def test_bill_deferral_requires_unmet_inventory_demand(tmp_path):
    initial, record, final, _, _ = _capture_deferral(tmp_path, 'commit')
    for label in ('state', 'after_state'):
        record[label]['inventory']['lab'] = 1
    assert funding_history_issues(initial, [record], final) == ['solid_funding_ordinary_frontier_unproven']


def test_bill_deferral_requires_unmet_demand_across_whole_horizon(bill_deferral):
    record, plan = bill_deferral
    shared = record['planning_diagnostics']['candidate_evidence'][plan['id']]['shared_bill_craft']
    shared['bounded_workload_demands'] = {'lab': 1, 'science': 2}
    record['state']['factory'].update(research='study', research_progress=0.5)
    stock = record['state']['inventory']
    stock.update(lab=1, science=1)
    assert _ordinary_frontier_matches(record, plan, {}, {}, {}, None)
    stock['science'] = 2
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)
    stock['science'] = 1
    record['state']['factory']['entities']['store'] = {'output': {'science': 1}}
    assert not _ordinary_frontier_matches(record, plan, {}, {}, {}, None)


@pytest.mark.parametrize('collectible, direct, valid', [
    (1, 0, True), (2, 0, False), (4, 0, False),
    (4, 4, True), (6, 4, False),
])
def test_bill_deferral_requires_intermediate_batches(bill_deferral, collectible, direct, valid):
    from test_bill_craft_defer import context, frontier, memory
    from jev_factorio.planning.decision_support import defer_gather_until_bill_craft

    record, plan = bill_deferral
    item = plan['steps'][0]['item']
    record['state']['factory']['entities']['belt-store'] = {'output': {item: collectible}}
    if direct:
        record['state']['factory'].update(research='study', research_progress=0.5)
        shared = record['planning_diagnostics']['candidate_evidence'][plan['id']]['shared_bill_craft']
        shared['bounded_workload_demands'][item] = direct
    else:
        state, catalog, plans = frontier()
        state.factory['entities']['belt-store'] = {'output': {item: collectible}}
        retained, _ = defer_gather_until_bill_craft(plans, context(state, catalog, plans),
                                                  state, memory(state))
        assert (len(retained) == 1) is valid
    assert _ordinary_frontier_matches(record, plan, {}, {}, {}, None) is valid


@pytest.mark.parametrize('cause, reason', [
    ('extract', 'kit_acquisition_failure_budget'),
    ('craft', 'kit_acquisition_failure_budget'),
    ('version', 'kit_catalog_changed'),
    ('recipe', 'kit_catalog_changed'),
    ('cycle', 'kit_catalog_unavailable'),
    ('missing_ingredients', 'kit_catalog_unavailable'),
    ('missing_products', 'kit_catalog_unavailable'),
    ('unrelated_enabled', 'kit_catalog_unavailable'),
    ('unrelated_quantity', 'kit_catalog_unavailable'),
    ('unrelated_unlocked_quantity', 'kit_catalog_unavailable'),
    ('unrelated_duplicate', 'kit_catalog_unavailable'),
])
def test_coal_bill_release_requires_observed_inputs(tmp_path, cause, reason):
    from collections import Counter
    import json
    from jev_factorio.complete_capture import project_record
    from jev_factorio.planning import coal_funding, solid_funding
    from jev_factorio.research_log import Redactor
    from test_coal_kit_funding import Backend, controller
    from test_factory import recipe

    backend = Backend('craft' if cause == 'craft' else 'output')
    loop = controller(backend, tmp_path, solid_science_policy=True)
    snapshot = loop._observe()
    kit = next(p for p in loop._compile_candidates(snapshot)[0] if p.id.startswith('coal-kit:'))
    loop._commit_solid(kit, snapshot)
    original = coal_funding.bill_catalog_inputs(loop.memory.coal_funding['kit'], loop.catalog,
                                               snapshot.researched or [])
    drill = loop.catalog.recipes['electric-mining-drill']
    if cause == 'extract':
        loop.memory.failures['factory:factory_extract:kit:storage'] = 2
    elif cause == 'craft':
        # The exhausted craft is later in the bill. Its budget includes the kit failure.
        assert kit.steps[0].item != 'electric-mining-drill'
        loop.memory.failures.update({kit.id: 1, 'factory:factory_craft:electric-mining-drill': 1})
    elif cause == 'version':
        loop.catalog = replace(loop.catalog, version='2.0.99')
    elif cause == 'recipe':
        drill['energy'] *= 2
    elif cause.startswith('missing_'):
        del drill[cause.removeprefix('missing_')]
    elif cause.startswith('unrelated_'):
        unrelated = recipe('unrelated', {'stone': 1})
        loop.catalog.recipes['unrelated'] = unrelated
        if cause == 'unrelated_enabled':
            del unrelated['enabled']
        elif cause == 'unrelated_duplicate':
            loop.catalog.recipes['other-key'] = deepcopy(unrelated)
        else:
            unrelated['ingredients'][0]['amount'] = -1
            if cause == 'unrelated_unlocked_quantity':
                unrelated['enabled'] = False
                loop.catalog.technologies['unrelated-unlock'] = {
                    'effects': [{'type': 'unlock-recipe', 'recipe': 'unrelated'}]}
                backend.state.researched.append('unrelated-unlock')
    else:
        drill['ingredients'][0]['name'] = 'electric-mining-drill'
    initial = asdict(loop.memory)
    row = loop.step()
    final = asdict(loop.memory)
    assert row['decision'] is None and final['coal_funding'] is None
    row = project_record(json.loads(json.dumps(row)), Redactor({}), Counter(), initial['solid_intents'])
    assert final['failures'][kit.id] == 2
    release = row['history'][-1]
    assert release['kind'] == 'coal_kit_abandoned' and release['reason'] == reason
    assert not funding_history_issues(initial, [row], final)
    assert set(loop._model_history()[-1]) == {'kind', 'reason', 'tick', 'key'}

    issue = 'solid_funding_coal_transition_unproven'
    for wrong in {'kit_acquisition_failure_budget', 'kit_catalog_changed', 'kit_catalog_unavailable'} - {reason}:
        release['reason'] = final['history'][-1]['reason'] = wrong
        assert issue in funding_history_issues(initial, [row], final)
    release['reason'] = final['history'][-1]['reason'] = reason
    if cause in {'extract', 'craft'}:
        # A post-selection count cannot prove exhaustion at observation time.
        previous = deepcopy(initial)
        previous['failures'].clear()
        assert issue in funding_history_issues(previous, [row], final)
    else:
        # Even a matching hash cannot turn an unchanged catalog into a release.
        unchanged, checkpoint = deepcopy(row), deepcopy(final)
        inputs = unchanged['coal_kit_evidence']['release_inputs']
        inputs['catalog'] = original
        for history in (unchanged['history'], checkpoint['history']):
            history[-1]['inputs_sha256'] = solid_funding.digest(inputs)
        assert issue in funding_history_issues(initial, [unchanged], checkpoint)
    if cause == 'extract':
        stale = deepcopy(row)
        for label in ('state', 'after_state'):
            stale[label]['factory']['entities']['kit:storage']['output'].clear()
        assert issue in funding_history_issues(initial, [stale], final)
    proof = row['coal_kit_evidence'].pop('release_inputs')
    assert issue in funding_history_issues(initial, [row], final)
    proof['catalog']['version'] = '2.0.98'
    row['coal_kit_evidence']['release_inputs'] = proof
    assert issue in funding_history_issues(initial, [row], final)
