"""Read-only reconciliation of bounded kit funding in retained gameplay logs.

This checks consistency, not authenticity or native acceptance.  Checkpoints own
funding; telemetry cannot release it or authorize construction.  A record stores
one detached state plus bounded transition proofs in the existing history ring.
Legacy records without this contract are usable only with the policy disabled.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import re
from dataclasses import asdict, replace
from collections import Counter
from types import SimpleNamespace

from .planning import coal_funding, solid_funding
from .telemetry import fingerprint, validate_attempt
from .skills import Step
from .state import GameSnapshot

SCHEMA = 1
KINDS = frozenset({'solid_kit_committed', 'solid_kit_abandoned', 'solid_kit_paid_handoff'})
REASONS = frozenset({'kit_deadline', 'kit_failure_budget', 'kit_action_budget',
                     'kit_endpoint_or_layout_changed', 'kit_catalog_changed',
                     'kit_demand_or_payback_changed', 'kit_evidence_unavailable'})


def _encoded(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def _same(left: object, right: object) -> bool:
    # Type-sensitive: Python's True == 1 is not a schema match.
    return _encoded(left) == _encoded(right)


def _identity(state: dict) -> dict:
    return {k: v for k, v in state.items() if k != 'actions'}


def _tick(value: object) -> bool:
    return type(value) is int and 0 <= value <= 2**53 - 1


def _budget(values: object, key: str) -> int | None:
    value = values.get(key, 0) if isinstance(values, dict) else None
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _funding_events(history: object) -> list[dict]:
    from .memory import ordinary_history
    ordinary = ordinary_history(history)
    return [event for event in ordinary if isinstance(event, dict)
            and isinstance(event.get('kind'), str)
            and event['kind'].startswith('solid_kit_')]


def _validate_transition(event: dict, minimum: int, maximum: int, intents: list,
                         *, new: bool = False) -> None:
    kind = event['kind']
    fields = {'kind', 'key', 'tick', 'funding'} | ({'reason'} if kind == 'solid_kit_abandoned' else set())
    if kind == 'solid_kit_committed' and (new or 'step' in event):
        fields.add('step')
        _kit_step(event['step'])
    if kind == 'solid_kit_committed' and (new or 'acquisition' in event):
        fields.add('acquisition')
    if (kind not in KINDS or set(event) != fields or not _tick(event.get('tick'))
            or not minimum <= event['tick'] <= maximum):
        raise ValueError('Invalid funding transition schema')
    solid_funding.validate_state(event['funding'], event['tick'], intents)
    proof = event['funding']
    if kind == 'solid_kit_committed' and proof['actions'] == 1 and proof['started_tick'] != event['tick']:
        raise ValueError('First funding commit must establish its own start tick')
    if kind == 'solid_kit_abandoned' and (
            event.get('reason') == 'kit_deadline' and event['tick'] < proof['deadline_tick']
            or event.get('reason') == 'kit_action_budget' and proof['actions'] != solid_funding.MAX_ACTIONS):
        raise ValueError('Abandonment contradicts its intrinsic budget proof')
    key = event['funding']['key'] + ('' if kind == 'solid_kit_paid_handoff' else ':kit')
    if event['key'] != key or kind == 'solid_kit_abandoned' and event['reason'] not in REASONS:
        raise ValueError('Invalid funding transition identity')


def _kit_step(value: dict) -> Step:
    if not isinstance(value, dict) or set(value) != set(Step.__dataclass_fields__):
        raise ValueError('Invalid captured kit step')
    step = Step(**value)
    if (step.action, step.effect) not in {('factory_craft', 'inventory'), ('factory_extract', 'transfer')}:
        raise ValueError('Invalid kit action or effect')
    return step


def _catalog_from_evidence(value, binding, record, tick):
    from .planning.catalog import Catalog
    if not isinstance(value, dict) or set(value) != {'catalog', 'reserved', 'technologies', 'recipes', 'stack_sizes'}:
        return None
    data = value['catalog']
    if (not isinstance(data, dict) or set(data) != {'recipes', 'hand_categories', 'version'}
            or len(data['recipes']) > solid_funding.MAX_EXPANSIONS):
        return None
    if (not isinstance(binding, dict) or binding.get('catalog_sha256') != solid_funding.digest(data)
            or binding['observed_tick'] > tick
            or binding.get('version') != data['version']
            or binding.get('acquisition_sha256') != solid_funding.digest({k: v for k, v in value.items() if k != 'reserved'})):
        return None
    runtime = record['state'].get('factory', {}).get('acceptance_runtime', {})
    if runtime and runtime.get('mods', {}).get('base') != data['version']:
        return None
    if set(value['recipes']) & set(data['recipes']) or len(value['recipes']) + len(data['recipes']) > 512:
        return None
    return Catalog.from_dict({**data, 'recipes': {**data['recipes'], **value['recipes']},
        'technologies': value['technologies'], 'machines': {}, 'stack_sizes': value['stack_sizes']})


def _observed_reservations(snapshot, reservations, exclude=None):
    from . import solid_routes
    reserved = Counter()
    for owner, held in reservations.items():
        if owner != exclude: reserved.update(held)
    for route in solid_routes.routes(snapshot).values():
        if route.get('parts'): reserved.update(solid_routes.remaining(route))
    if 'coal_supply' in snapshot.factory:
        from . import coal_supply as coal
        sources = coal.sources(snapshot)
        if snapshot.factory['coal_supply']['committed']:
            if not all(coal.current(source, snapshot) for source in sources.values()):
                raise ValueError('Coal commitment is not current')
            paid_routes = {key: route for key, route in solid_routes.routes(snapshot).items() if route.get('parts')}
            reserved.update(coal.reserved_components(sources, paid_routes))
    return dict(reserved)


def _acquisition_matches(commit: dict, record: dict, proof: dict, budgets: dict,
                         reservations: dict, outcomes: list, bindings: dict) -> bool:
    from .planning import solid_investment
    from . import solid_routes
    if record.get('capital_investment') is not None:
        return False
    value = commit.get('acquisition')
    catalog = _catalog_from_evidence(value, bindings.get(proof['key']), record, proof['started_tick'])
    if catalog is None:
        return False
    snapshot = GameSnapshot(**record['state'])
    row = snapshot.factory['solid_routes']['routes'][proof['route']]
    if solid_funding.catalog_digest(row, snapshot, catalog) != proof['catalog_sha256']:
        return False
    reserved = _observed_reservations(snapshot, reservations)
    if not _same(dict(reserved), value['reserved']):
        return False
    if (snapshot.factory.get('crafting_queue', 0)
            or any(route['pending'] or route['state'] == 'building' and route['target']['inventory'] == 'input'
                   for route in solid_routes.routes(snapshot).values())):
        return False
    demand, _ = solid_investment.requirements(snapshot, catalog, reserved=dict(reserved))
    offer = solid_investment.offer_value(row, snapshot, catalog, demand, outcomes)
    if not offer.get('eligible'):
        return False
    expected, _ = solid_investment._kit_offer(row, snapshot, catalog, offer,
                                             reserved=dict(reserved), failures=budgets)
    return expected is not None and _same(asdict(expected.steps[0]), commit['step'])


def _solid_build_admitted(record, plan, step, reservations, outcomes, bindings, funding, budgets, job):
    from .planning import solid_investment
    from . import coal_supply as coal
    snapshot = GameSnapshot(**record['state'])
    marker = (plan.materials or {}).get(solid_investment.MARKER)
    if step.action != 'factory_solid_build':
        return marker is None  # Ordinary work cannot impersonate a kit commitment.
    if coal.is_network_route(step.parameters, snapshot) and marker is None:
        return True
    value = record.get('planning_diagnostics', {}).get('solid_build_admission')
    if (not isinstance(value, dict) or set(value) != {'plan_id', 'step_sha256', 'observed_tick', 'funding', 'acquisition'}
            or value['plan_id'] != plan.id or value['step_sha256'] != fingerprint(asdict(step))
            or not _same(value['observed_tick'], snapshot.tick)):
        return False
    row = snapshot.factory['solid_routes']['routes'].get(step.parameters['route'])
    if row is None:
        return False
    key = solid_funding.project_key(row)
    catalog = _catalog_from_evidence(value['acquisition'], bindings.get(key), record, snapshot.tick)
    if catalog is None:
        return False
    reserved = _observed_reservations(snapshot, reservations, exclude=plan.id)
    expected_funding = funding
    if funding is not None and _native_bound(funding, record, paid=True, observation='state'):
        expected_funding = None  # The observer hands off before dispatch.
    if not _same(value['acquisition']['reserved'], reserved) or not _same(value['funding'], expected_funding):
        return False
    from .craft_jobs import CraftJob
    return solid_investment.fresh_permission(plan, step, snapshot, catalog, outcomes=outcomes,
        reserved=reserved, job=CraftJob.from_dict(job) if job is not None else None,
        funding=expected_funding, failures=budgets)


def _project_failure_floor(key: str, budgets: dict) -> int | None:
    from .solid_routes import MAX_BELTS
    parts = ['kit', 'receive', 'send', *[f'belt:{index}' for index in range(1, MAX_BELTS + 1)]]
    counts = [_budget(budgets, key + ':' + part) for part in parts]
    return None if None in counts else max(counts)


def _project_budget_open(key: str, budgets: dict, step_value: dict | None = None) -> bool:
    """Construction limits apply even when the next kit action was not captured."""
    floor = _project_failure_floor(key, budgets)
    if floor is None or floor >= 2:
        return False
    if step_value is None:
        return True
    step = _kit_step(step_value)
    parameters = step.parameters or {}
    ordinary = 'factory:' + step.action + ':' + parameters.get('role', parameters.get('recipe', ''))
    count = _budget(budgets, ordinary)
    return count is not None and budgets.get(key + ':kit', 0) + count < 2


def _native_bound(state: dict, record: dict, *, paid: bool = False,
                  observation: str = 'after_state') -> bool:
    factory = record.get(observation, {}).get('factory', {})
    row = factory.get('solid_routes', {}).get('routes', {}).get(state['route'])
    if not isinstance(row, dict) or not solid_funding.bound(state, row):
        return False
    # The parent analyzer separately validates the full paid prefix, native
    # receipts and exact initial/final controller commitments.
    if paid:
        return row.get('state') in {'building', 'ready'} and bool(row.get('parts'))
    return row.get('state') == 'proposed'


def _new_history(previous: list, current: list) -> list:
    # Compare occurrences, not value hashes: two genuine commits at the same
    # game tick may have identical plan events but different funding proofs.
    overlap = next((size for size in range(min(len(previous), len(current)), 0, -1)
                    if _same(previous[-size:], current[:size])), 0)
    if len(current) > 8 or overlap < len(previous) and len(current) < 8:
        raise ValueError('History discontinuity cannot be explained by ring truncation')
    return current[overlap:]


def _selection_matches(record: dict, plan_id: str, expected_source=None) -> bool:
    decision = record.get('decision')
    fields = {'plan_id', 'source', 'reason', 'state', 'questions', 'answers', 'utilities',
              'model_called', 'diagnostics'}
    if (not isinstance(plan_id, str) or not plan_id
            or not isinstance(decision, dict) or set(decision) != fields
            or decision.get('plan_id') != plan_id
            or not isinstance(decision.get('reason'), str) or type(decision.get('model_called')) is not bool
            or any(not isinstance(decision.get(key), dict) for key in
                   ('state', 'questions', 'answers', 'utilities', 'diagnostics'))):
        return False
    source, called, policy = decision['source'], decision['model_called'], record.get('policy')
    if source == 'mock' and any(record.get(label, {}).get('world_kind') != 'mock' for label in ('state', 'after_state')):
        return False
    if record.get('model_call') is not called or expected_source is not None and source != expected_source:
        return False
    if not ((policy == 'deterministic' and source == 'deterministic' and not called)
            or policy in {'jev', 'hybrid'} and source in {'jev', 'mock'} and called
            or policy == 'hybrid' and (source == 'deterministic-singleton' and not called
                                      or source == 'deterministic-fallback')):
        return False
    return True


def _has_route_commitments(source):
    connector = source.get('connector_ownership')
    return (any(source.get(name) for name in (
                'solid_commitments', 'coal_commitments', 'output_commitments',
                'input_commitments', 'outpost_commitments', 'successor_projects'))
            or connector is not None and (not isinstance(connector, dict) or connector.get('routes') != {}))


def _bounded_demands_match(demands, local, factory):
    """Check horizon_demands bounds without the research or machine catalog."""
    item, amount = local['item'], local['inventory_target']
    if not isinstance(demands, dict) or item not in demands:
        return False
    if local['ultimate_goal'] != 'rocket_launch':
        return _same(demands, {item: amount})
    # Only the local coal objective can be raised by burner demand.
    local_limit = max(amount, 50) if item == 'coal' else amount
    progress = factory.get("research_progress", 0)
    research_possible = (isinstance(factory.get("research"), str) and bool(factory["research"])
                         and type(progress) in {int, float} and math.isfinite(progress)
                         and 0 <= progress < 1)
    research_items = 0
    for name, count in demands.items():
        if not isinstance(name, str) or not name or type(count) is not int or count <= 0:
            return False
        if name == item:
            if count < amount:
                return False
            if count <= local_limit:
                continue
        if not research_possible or count > 40:
            return False
        research_items += 1
    return research_items <= 8


def _bill_deferral_matches(record, selected):
    """Check the visible prerequisites without reconstructing the missing gather or catalog."""
    if (record.get('factory_scheduling', 'ready-work') != 'ready-work'
            or any(record.get(name) is not None for name in (
                'capital_investment', 'solid_funding', 'coal_funding'))
            or record.get('reservations') or _has_route_commitments(record)):
        return False
    snapshot = GameSnapshot(**record['state'])
    factory = snapshot.factory
    if (factory.get('coal_supply', {}).get('committed')
            or (factory.get('connector_ownership') or {}).get('routes')
            or any(row.get('parts') for row in (factory.get('output_buffers', {}).get('sources') or {}).values())
            or any(row.get('state') != 'proposed'
                   for group, field in (('solid_routes', 'routes'), ('input_routes', 'sources'),
                                        ('mining_outposts', 'sources'))
                   for row in (factory.get(group, {}).get(field) or {}).values())):
        return False

    materials = selected.materials or {}
    bill = materials.get('shared_bill_craft')
    local = materials.get('local_objective')
    intent = materials.get('work_intent')
    if not all(isinstance(value, dict) for value in (bill, local, intent, materials.get('batches'))):
        return False
    step = selected.steps[0]
    parameters = step.parameters or {}
    target = bill.get('bill_inventory_target')
    carried = bill.get('inventory_now')
    produced = bill.get('planned_product_units')
    batches = parameters.get('batches')
    if (intent.get('scope') != 'lookahead' or not _same(intent.get('observed_tick'), snapshot.tick)
            or local.get('ultimate_goal') != selected.goal
            or not isinstance(local.get('item'), str) or not local['item']
            or type(local.get('inventory_target')) is not int or local['inventory_target'] <= 0
            or bill.get('basis') != 'current_catalog_shared_material_bill'
            or not _same(bill.get('observed_tick'), snapshot.tick)
            or bill.get('local_target_item') != local['item']
            or not _same(bill.get('local_target_amount'), local['inventory_target'])
            or bill.get('craft_item') != step.item
            or type(target) is not int or type(carried) is not int or not 0 <= carried < target
            or not _same(snapshot.inventory.get(step.item, 0), carried)
            or type(produced) is not int or produced < target - carried
            or type(batches) is not int or batches <= 0 or produced % batches
            or not _same(step.threshold, carried + produced)
            or not step.costs or step.effect != 'craft_job_complete'
            or not isinstance(parameters.get('receipt'), str) or not parameters['receipt']
            or factory.get('player_connected') is not True or factory.get('player_bound') is not True
            or not _same(factory.get('crafting_queue'), 0)
            or not _same(factory.get('craft_jobs_protocol'), 1)
            or not step.allowed(snapshot) or step.satisfied(snapshot)):
        return False
    # The controller rebuilds scheduling evidence for the retained craft.
    # Its native output and bounded demand must agree with the plan.
    evidence = record['planning_diagnostics'].get('candidate_evidence')
    row = evidence.get(selected.id) if isinstance(evidence, dict) else None
    if (not isinstance(row, dict) or set(evidence) != {selected.id}
            or not _same(row.get('compiler_order'), 0)
            or not _same(row.get('local_target'), local)
            or row.get('work_scope') != 'lookahead' or row.get('unknowns') != []
            or type(row.get('urgency')) is not int or row['urgency'] != 0
            or row.get('research_deadline_tick') is not None):
        return False
    shared = row.get('shared_bill_craft')
    start = row.get('craft_start_evidence')
    demands = shared.get('bounded_workload_demands') if isinstance(shared, dict) else None
    if not _bounded_demands_match(demands, local, factory):
        return False
    # The scheduler expands only the shortfall against forecast stock. Even
    # without recipes, unreserved inventory and collectible outputs are known.
    from .planning.demand import SupplyLedger
    try:
        stock = SupplyLedger.capture(snapshot, SimpleNamespace(recipes={})).forecast_stock()
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError):
        return False
    # The recorded target counts recipe ingredients. The same item can also
    # appear as a top-level demand, and each batch can cover both uses.
    units_before_last_batch = target + demands.get(step.item, 0) - (produced - produced // batches)
    if stock.get(step.item, 0) + 1e-9 >= units_before_last_batch:
        return False
    return (isinstance(start, dict)
            and any(stock.get(item, 0) < amount for item, amount in demands.items())
            and shared.get('basis') == 'current_catalog_shared_material_bill_and_native_recipe'
            and shared.get('forecast_is_not_paid_stock_or_completed_output') is True
            and shared.get('background_overlap_requires_native_admission') is True
            and _same(shared.get('observed_tick'), snapshot.tick)
            and shared.get('local_target_item') == local['item']
            and shared.get('craft_item') == step.item
            and _same(shared.get('bounded_bill_inventory_target'), target)
            and _same(shared.get('inventory_now'), carried)
            and _same(shared.get('unfilled_bill_units'), target - carried)
            and _same(shared.get('expected_products_after_native_verification'), produced)
            and _same(start.get('observed_tick'), snapshot.tick)
            and start.get('native_recipe') == parameters.get('recipe')
            and all(start.get(key) is True for key in (
                'input_costs_match_native_recipe', 'inputs_in_inventory_now',
                'recipe_unlocked_and_handcraftable', 'player_connected_and_bound',
                'crafting_queue_empty', 'craft_job_protocol_ready',
                'native_receipt_required_for_completion'))
            and _same(start.get('expected_products_after_native_verification'), {step.item: produced}))


def _independent_research_gather(record, selected, snapshot, base_id):
    """BackgroundWorkLoop can replace a research wait even with no craft job."""
    research = snapshot.factory.get('research')
    if (record.get('background_work') is not True or selected.goal != 'rocket_launch'
            or not research or research in (snapshot.researched or [])
            or not snapshot.factory.get('entities', {}).get('utility:lab')):
        return False
    diagnostics = record['planning_diagnostics']
    if 'independent_research_gather_ids' in diagnostics:
        ids = diagnostics['independent_research_gather_ids']
        return isinstance(ids, list) and base_id in ids

    # Older captures lack per-plan origin. Campaign runs record independent
    # eligibility, and a selected prefetch carries its own bound local demand.
    evidence = record.get('background_eligibility') or {}
    if evidence.get('job_active') is False and evidence.get('reason') == 'eligible_work':
        return True
    materials = selected.materials or {}
    local = materials.get('local_objective') or {}
    item, amount = local.get('item'), local.get('inventory_target')
    return (local.get('ultimate_goal') == selected.goal and item and type(amount) is int and amount > 0
            and _same(materials.get('work_intent', {}).get('observed_tick'), snapshot.tick)
            and selected.description.startswith(f'Prefetch research supply: {amount} {item}. '))


def _capital_gather_bound(snapshot, plan_id, marker, investment):
    from .planning import capital

    if not isinstance(marker, dict) or set(marker) != {'spec', 'stage', 'observed_tick'}:
        return False
    spec, stage = marker['spec'], marker['stage']
    try:
        capital.validate_spec(spec)
        if investment is not None:
            capital.validate_state(investment, snapshot.tick)
            if (not _same(spec, investment['spec']) or snapshot.tick >= investment['deadline_tick']):
                return False
    except (ValueError, TypeError, KeyError):
        return False
    entity = snapshot.factory.get('entities', {}).get(spec['role'])
    if investment is None or investment['unit_number'] is None:
        if entity is not None or stage != 'kit':
            return False
    elif (not isinstance(entity, dict) or entity.get('name') != spec['machine']
          or not _same(entity.get('unit_number'), investment['unit_number']) or stage != 'supply'):
        return False
    return (plan_id.startswith(f"{spec['key']}:{stage}:factory:factory_gather:")
            and _tick(marker['observed_tick']) and marker['observed_tick'] <= snapshot.tick)


def _gather_identity_matches(record, plan_id, selected, history, session_id, *,
                             deferred=False, legacy_background=False, late_capital=False,
                             recompiled_capital=False):
    """Recover the base gather before accepting its failure-budget identity."""
    from .planning.decision_support import _position
    from .planning.factory import FactoryPlanner
    from .planning.gather_remainder import gather_remainder_plan
    from .skills import Plan
    from .factory_contract import canonical_resource_site

    snapshot = GameSnapshot(**record['state'])
    prefix, marker, tail = plan_id.rpartition('factory:factory_gather:')
    match = re.match(r'(wood|coal|iron-ore|copper-ore|stone):target:([1-9][0-9]*):site:', tail)
    if not marker or not match or (deferred and prefix):
        return False
    resource, target_text = match.groups()
    target = int(target_text)
    carried = snapshot.inventory.get(resource, 0)
    if (type(carried) is not int or carried < 0
            or not 0 < target - carried <= (1 if resource == 'wood' else 50)):
        return False
    planner = FactoryPlanner.__new__(FactoryPlanner)
    planner.factory = snapshot.factory
    identity = planner._fair_resource_identity(resource, target)
    if identity is None:
        return False
    site = snapshot.factory['fair_resource_targets'][resource]
    parameters = {'resource': resource, 'quantity': target - carried}
    if resource == 'wood':
        parameters['site'] = canonical_resource_site(site, resource)
        if parameters['site'] is None:
            return False
    step = Step('factory_gather', 'inventory', resource, target, parameters=parameters)
    if deferred:
        if (not selected.steps or resource == selected.steps[0].item
                or not step.allowed(snapshot) or step.satisfied(snapshot)
                or _position(snapshot.player_position) is None or _position(site['position']) is None):
            return False
    base_id = prefix + marker + identity
    gather = Plan(base_id, selected.goal, 'Gather', (step,))
    if plan_id == selected.id:
        if (len(selected.steps) != 1 or selected.steps[0].action != step.action
                or selected.steps[0].item != resource or selected.steps[0].effect != step.effect
                or not _same(selected.steps[0].threshold, target)
                or not _same(selected.steps[0].parameters, step.parameters)):
            return False
        gather = replace(selected, id=base_id)
    if late_capital or recompiled_capital:
        return ((not deferred or recompiled_capital) and plan_id == base_id and resource in snapshot.nearby_resources
                and step.allowed(snapshot) and not step.satisfied(snapshot)
                and (plan_id != selected.id or not selected.steps[0].costs))
    diagnostics = record['planning_diagnostics']
    boundary = diagnostics.get('background_gather_boundary')
    if diagnostics['schema'] == 1 and (
            legacy_background or _independent_research_gather(record, selected, snapshot, base_id)):
        return plan_id == base_id  # Before background remainder compilation.
    if boundary in ('active_job', 'research_wait'):
        from .planning.background_gather import remainder_from_progress

        if plan_id != selected.id:
            # The reconstructed raw step needs the planner's gather timeout,
            # not the generic Step default, for the exact prior step comparison.
            gather = replace(gather, steps=(replace(step, timeout_ticks=18000),))
        # The frontier supplies only the verified receipt for this boundary.
        progress = history[0] if history else None
        return remainder_from_progress(gather, snapshot, progress, session_id).id == plan_id
    # Old unpinned schema-2 captures used the base helper. This is read-only
    # compatibility, never a fallback for a stripped modern selection record.
    if boundary is None and (legacy_background or record.get('background_work') is True) and (
            record.get('code_revision') is not None or any(
                entry.get('kind') in ('background_gather_prepared', 'background_gather_settled')
                or 'settlement_sha256' in entry for entry in history)):
        return False
    return gather_remainder_plan(gather, snapshot, history, session_id).id == plan_id


def _partial_gather_reconciled(receipt, record, fresh, plan, index, pending, attempt):
    """Only a pending gather reconciliation can create a new partial receipt."""
    try:
        from .skills import Plan
        snapshot = GameSnapshot(**record['state'])
        owned = Plan.from_dict(plan)
        step = owned.steps[index]
        quantity = (step.parameters or {}).get('quantity')
        observed = snapshot.inventory.get(step.item, 0)
        # Poll reconciliation records one observation and does not dispatch.
        return (record.get('action') == 'reconcile'
                and _same(record['state'], record.get('after_state'))
                and not any(e.get('kind') == 'plan_committed' for e in fresh)
                and sum(e.get('kind') == 'gather_partial_progress' for e in fresh) == 1
                and isinstance(pending, dict) and isinstance(attempt, dict)
                and pending.get('action') == attempt.get('action') == 'factory_gather'
                and attempt.get('plan_id') == owned.id
                and _same(attempt.get('step_index'), index)
                and attempt.get('step_sha256') == fingerprint(asdict(step))
                and _same(attempt.get('started_tick'), pending.get('started_tick'))
                and _tick(pending.get('started_tick')) and pending['started_tick'] <= snapshot.tick
                and pending.get('dispatch') in {'prepared', 'ambiguous'}
                and type(pending.get('polls')) is int and pending['polls'] > 0
                and step.action == 'factory_gather' and step.effect == 'inventory'
                and (step.parameters or {}).get('resource') == step.item
                and type(quantity) is int and quantity > 0
                and type(observed) in {int, float} and math.isfinite(observed)
                and 0 <= step.threshold - quantity < observed < step.threshold
                and _same(receipt.get('plan'), plan) and _same(receipt.get('step_index'), index)
                and receipt.get('session_id') == snapshot.session_id
                and _same(receipt.get('tick'), snapshot.tick)
                and _same(receipt.get('started_tick'), pending.get('started_tick'))
                and receipt.get('attempt_id') == attempt.get('id')
                and isinstance(attempt.get('id'), str) and bool(attempt['id'])
                and _same(receipt.get('observed_inventory'), observed)
                and any(e.get('kind') == 'plan_failed' and e.get('plan') == owned.id
                        and e.get('tick') == snapshot.tick
                        for e in fresh[fresh.index(receipt) + 1:]))
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        return False


def _ordinary_frontier_matches(record: dict, definition: dict, budgets: dict,
                               initial_attribution: dict, final_attribution: dict,
                               funding, *, committed=False, selection_memory=None,
                               capital_at_selection=None) -> bool:
    from .planning import connection_identity, fuel_failure_budget
    from .skills import Plan
    diagnostics = record.get('planning_diagnostics')
    if (not isinstance(diagnostics, dict) or diagnostics.get('schema') not in (1, 2)
            or type(diagnostics.get('schema')) is not int
            or diagnostics.get('boundary') != 'post_capability_frontier'
            or not _same(diagnostics.get('observed_tick'), record['state']['tick'])):
        return False
    key = definition.get('id')
    fields = ('generated_plan_ids', 'eligible_plan_ids', 'duplicate_plan_ids',
              'deferred_plan_ids', 'ranked_plan_ids')
    for field in fields:
        values = diagnostics.get(field)
        if (not isinstance(values, list)
                or any(not isinstance(value, str) or not value for value in values)):
            return False
    generated, eligible, duplicates, deferred, ranked = (diagnostics[field] for field in fields)

    research_ids = diagnostics.get('independent_research_gather_ids', [])
    if (not isinstance(research_ids, list) or len(research_ids) > 8
            or any(value not in generated or ':remainder-quantity:' in value
                   or 'factory:factory_gather:' not in value or _budget(budgets, value) not in (0, 1)
                   for value in research_ids)
            or len(set(research_ids)) != len(research_ids)):
        return False
    if research_ids and (diagnostics['schema'] != 1 or set(research_ids) != {
            value for value in generated if 'factory:factory_gather:' in value}):
        return False

    # A changed receipt has no recorded effective tick. Every connection
    # under that prefix must still agree on whether the floor applied.
    floor_states = {}

    selected = Plan.from_dict(definition)
    recompiled = diagnostics.get('capital_recompiled_gather_ids', [])
    if (not isinstance(recompiled, list)
            or any(not isinstance(value, str) or value not in generated
                   or ':remainder-quantity:' in value or not value.startswith('factory:factory_gather:')
                   for value in recompiled)
            or len(set(recompiled)) != len(recompiled)
            or recompiled and (selected.goal != 'rocket_launch'
                               or record.get('factory_scheduling') != 'ready-work')):
        return False
    capital_gather_id = None
    selected_marker = (selected.materials or {}).get('capital_investment')
    origin = diagnostics.get('capital_frontier_gather')
    if origin is None and diagnostics['schema'] == 1 and capital_at_selection is not None and (
            generated == [selected.id] and selected_marker and ':remainder-quantity:' not in selected.id
            and selected.steps[0].action == 'factory_gather'):
        # The old frontier returned a retained gather as its only candidate.
        origin = {'id': selected.id, 'investment': selected_marker}
    if origin is not None:
        snapshot = GameSnapshot(**record['state'])
        if (selected.goal != 'rocket_launch' or record.get('factory_scheduling') != 'ready-work'
                or snapshot.factory.get('crafting_queue', 0) or funding is not None
                or not isinstance(origin, dict) or set(origin) != {'id', 'investment'}
                or origin['id'] not in generated or origin['id'] in deferred
                or not _capital_gather_bound(snapshot, origin['id'], origin['investment'], capital_at_selection)
                or not _same(origin['investment']['observed_tick'], snapshot.tick)
                or origin['id'] == selected.id and not _same(origin['investment'], selected_marker)
                or capital_at_selection is not None and generated != [origin['id']]
                or capital_at_selection is None and _budget(budgets, origin['investment']['spec']['key']) not in (0, 1)
                or _budget(budgets, origin['id']) not in (0, 1)):
            return False
        capital_gather_id = origin['id']
    if selection_memory is None:
        history = record.get('history', [])
        # Standalone frontier checks only have the captured record suffix.
        for index in range(len(history) - 1, -1, -1):
            event = history[index]
            if event.get('kind') == 'plan_committed' and event.get('plan') == selected.id:
                history = history[:index]
                break
        session_id = record['state'].get('session_id', '')
    else:
        history = selection_memory.history
        session_id = selection_memory.session_id

    background_active = getattr(selection_memory, 'background_job', None) is not None
    gather_history = history
    if 'background_gather_boundary' in diagnostics:
        boundary = diagnostics['background_gather_boundary']
        if (diagnostics['schema'] != 2 or record.get('background_work') is not True
                or record.get('factory_scheduling') != 'ready-work'
                or boundary not in ('active_job', 'research_wait', 'ordinary')
                or (boundary == 'active_job') != background_active):
            return False
        if boundary != 'ordinary':
            from .planning.background_gather import settled_progress

            if selection_memory is None:
                return False  # The record suffix is not a pre-selection checkpoint.
            progress = settled_progress(selection_memory, GameSnapshot(**record['state']),
                                        record.get('code_revision'))
            gather_history = [progress] if progress else []
    partial_ids = {entry['plan']['id'] for entry in history
                   if entry.get('kind') == 'gather_partial_progress'
                   and isinstance(entry.get('plan'), dict) and isinstance(entry['plan'].get('id'), str)}
    partial_bases = {fuel_failure_budget.REMAINDER.sub('', value) for value in partial_ids}

    def budget_matches(plan_id, rejected=None):
        late_capital = plan_id == capital_gather_id
        recompiled_capital = (plan_id in recompiled or diagnostics['schema'] == 1
                              and selected.goal == 'rocket_launch'
                              and record.get('factory_scheduling') == 'ready-work'
                              and not (record.get('background_work') is True
                                       and (record['state']['factory'].get('research')
                                            or diagnostics.get('independent_research_gather_ids')))
                              and plan_id.startswith('factory:factory_gather:')
                              and ':remainder-quantity:' not in plan_id)
        if ((late_capital or recompiled_capital or ':remainder-quantity:' in plan_id
             or plan_id in partial_bases or plan_id in deferred)
                and not _gather_identity_matches(record, plan_id, selected, gather_history, session_id,
                                                 deferred=plan_id in deferred,
                                                 legacy_background=background_active,
                                                 late_capital=late_capital,
                                                 recompiled_capital=recompiled_capital)):
            return False
        direct = _budget(budgets, plan_id)
        if direct is None:
            return False
        if plan_id.startswith('solid-project:') and plan_id.endswith(':kit'):
            direct = _project_failure_floor(plan_id.removesuffix(':kit'), budgets)
            if direct is None:
                return False
        if rejected is None and plan_id.startswith('coal-kit:'):
            from . import coal_supply
            snapshot = GameSnapshot(**record['state'])
            try:
                rows = coal_supply.sources(snapshot)
                targets = snapshot.factory['coal_supply']['targets']
                if (not rows or plan_id != coal_funding.project_key(targets)
                        or coal_funding.build_budget_exhausted(rows, budgets)):
                    return False
            except (ValueError, KeyError, TypeError, AttributeError):
                return False
        prefix, separator, suffix = plan_id.rpartition(connection_identity.PREFIX)
        legacy = prefix + separator if separator and suffix else None
        counts = {False: direct}
        if legacy is not None:
            floor = _budget(budgets, legacy)
            if floor is None:
                return False
            if _same(initial_attribution.get(legacy), final_attribution.get(legacy)):
                # Validate only this prefix against the intermediate budgets.
                stable = {legacy: initial_attribution[legacy]} if legacy in initial_attribution else {}
                counts = {not stable: connection_identity.connection_failures(plan_id, budgets, stable)}
            else:
                counts = {True: max(direct, floor)}
                for attribution in (initial_attribution, final_attribution):
                    if legacy not in attribution:
                        continue
                    try:
                        connection_identity.validate_attribution({legacy: attribution[legacy]}, budgets)
                    except ValueError:
                        continue
                    counts[False] = direct
                    break

        # An uncaptured alternative could be a site-aggregated service gather.
        coal = direct
        if rejected is not None and fuel_failure_budget._site(plan_id) is not None:
            plan = SimpleNamespace(id=plan_id, materials={'fuel_service': True},
                                   steps=[SimpleNamespace(action='factory_gather', parameters={'resource': 'coal'})])
            coal = fuel_failure_budget.acquisition_failures(plan, budgets)
        possible = {state for state, count in counts.items()
                    if (count < 2 if rejected is None else rejected in (count, max(count, coal)))}
        if legacy is not None:
            possible &= floor_states.get(legacy, possible)
            floor_states[legacy] = possible
        return bool(possible)

    if not all(budget_matches(value) for value in eligible):
        return False
    rejections = diagnostics.get('failure_budget_rejections')
    if not isinstance(rejections, list):
        return False
    rejected_counts = {}
    for row in rejections:
        if (not isinstance(row, dict) or set(row) != {'plan_id', 'reason', 'failures'}
                or not isinstance(row['plan_id'], str) or not row['plan_id']
                or row['reason'] != 'plan_failure_budget'
                or not _tick(row['failures']) or row['failures'] < 2):
            return False
        if row['plan_id'] in rejected_counts and rejected_counts[row['plan_id']] != row['failures']:
            return False
        plan_id = row['plan_id']
        if not budget_matches(plan_id, row['failures']):
            return False
        rejected_counts[row['plan_id']] = row['failures']
    # Budget counts are keyed by ID before filtering; every occurrence of a
    # rejected ID must be rejected, in generated order.
    if ([value for value in generated if value not in rejected_counts] != eligible
            or [value for value in generated if value in rejected_counts]
            != [row['plan_id'] for row in rejections]):
        return False
    # The first candidate cannot duplicate an earlier signature. All other
    # discarded occurrences must form an ordered subsequence of the input.
    # Match from the right so the last selected ID is marked discarded
    # whenever any ordered assignment of duplicate occurrences permits it.
    if key not in eligible:
        return False
    last = len(eligible) - 1 - eligible[::-1].index(key)
    positions = iter(range(len(eligible) - 1, 0, -1))
    discarded = set()
    for value in reversed(duplicates):
        index = next((i for i in positions if eligible[i] == value), None)
        if index is None:
            return False
        discarded.add(index)
    # Budgeting and ranking both keep the last definition for each ID,
    # unless duplicate removal between those stages discarded it.
    if last not in discarded:
        if fuel_failure_budget.acquisition_failures(selected, budgets) >= 2:
            return False
    if (coal_funding.MARKER in (selected.materials or {}) and len(selected.steps) == 1
            and coal_funding.failure_count(selected, budgets) >= 2):
        return False
    remaining = Counter(value for i, value in enumerate(eligible) if i not in discarded)
    if 'defer_reason' not in diagnostics:
        return False
    reason = diagnostics['defer_reason']
    if deferred:
        if (record.get('policy') != 'jev' or funding is not None
                or selection_memory is not None and selection_memory.status != 'running'
                or reason != 'complete_current_bill_craft_before_independent_raw_gather'
                or sum(remaining.values()) != 2 or len(deferred) != 1
                or deferred[0] == key or len(selected.steps) != 1
                or selected.steps[0].action != 'factory_craft_job'
                or committed or not _bill_deferral_matches(record, selected)):
            return False
    elif reason is not None:
        return False
    for value in deferred:
        if remaining[value] <= 0:
            return False
        remaining[value] -= 1
    if any(value in deferred or remaining[value] <= 0 for value in ranked):
        return False
    frontier = diagnostics.get('candidate_frontier')
    if not isinstance(frontier, list) or not frontier:
        return False
    for item in frontier:
        if (not isinstance(item, dict) or set(item) != {'id', 'sha256'}
                or not isinstance(item['id'], str) or not item['id']
                or not isinstance(item['sha256'], str) or len(item['sha256']) != 64
                or any(c not in '0123456789abcdef' for c in item['sha256'])):
            return False
    ids = [item['id'] for item in frontier]
    if len(set(ids)) != len(ids) or ids != diagnostics.get('ranked_plan_ids'):
        return False
    matches = [item for item in frontier if item['id'] == key]
    return len(matches) == 1 and matches[0]['sha256'] == fingerprint(definition)


def _kit_plan_observed(proof: dict, record: dict, tick: int, fresh: list,
                       seen_attempts: set[str], budgets: dict, reservations: dict,
                       outcomes: list, bindings: dict) -> bool:
    action = record.get('action')
    compatible = action in {'factory_craft', 'factory_extract'} or (
        action == 'observe' and record.get('verified') is False) or (
        action == 'verify' and record.get('verified') is True)
    decision = record.get('decision')
    if not _selection_matches(record, proof['key'] + ':kit'):
        return False
    commit = next((value for value in fresh if value.get('kind') == 'solid_kit_committed'
                   and _same(value.get('funding'), proof) and value.get('tick') == tick), {})
    step_value = commit.get('step')
    step = _kit_step(step_value)
    if not _acquisition_matches(commit, record, proof, budgets, reservations, outcomes, bindings) or step.satisfied(GameSnapshot(**record['state'])) or (
            action == 'verify' and not step.satisfied(GameSnapshot(**record['after_state']))):
        return False
    if action in {'factory_craft', 'factory_extract'}:
        if not _dispatch_admitted(step, record, proof['key'] + ':kit', reservations):
            return False
        verified = record.get('verified') is True
        values = record.get('attempt_outcomes', []) if verified else [record.get('attempt')]
        candidates = [value for value in values if isinstance(value, dict)
            and value.get('plan_id') == proof['key'] + ':kit' and value.get('action') == action
            and value.get('id') not in seen_attempts and value.get('origin') == 'new'
            and value.get('process_id') == record.get('process_id')
            and _tick(value.get('started_tick')) and tick <= value['started_tick'] <= record['after_state']['tick']]
        if len(candidates) != 1:
            return False
        attempt = candidates[0]
        validate_attempt(attempt, finished=verified)
        if step is not None and (step.action != action or attempt['step_index'] != 0
                or fingerprint(step_value) != attempt['step_sha256']
                or not _attempt_endpoint(attempt, step_value, record['state'])
                or step.satisfied(GameSnapshot(**record['state']))
                or verified and not step.satisfied(GameSnapshot(**record['after_state']))):
            return False
        dispatch = attempt['dispatch_phases'].get('dispatch', {})
        if verified:
            if (attempt.get('outcome') != 'verified' or attempt.get('finished_tick') != record['after_state']['tick']
                    or record.get('pending') is not None or record.get('attempt') is not None
                    or dispatch.get('status') != 'returned'):
                return False
        elif (not isinstance(record.get('pending'), dict) or record['pending'].get('action') != action
              or record['pending'].get('started_tick') != attempt['started_tick']
              or record['pending'].get('dispatch') not in {'returned', 'ambiguous'}
              or dispatch.get('status') != ('returned' if record['pending']['dispatch'] == 'returned' else 'failed')):
            return False
    plans = [(index, event) for index, event in enumerate(fresh)
             if event.get('kind') == 'plan_committed']
    return compatible and len(plans) == 1 and any(
        set(event) == {'kind', 'plan', 'source', 'tick'}
        and event.get('kind') == 'plan_committed' and event.get('plan') == proof['key'] + ':kit'
        and event.get('source') in {'deterministic', 'deterministic-singleton',
                                     'deterministic-fallback', 'jev', 'mock'}
        and event['source'] == decision['source']
        and _tick(event.get('tick')) and event['tick'] == tick
        and any(value.get('kind') == 'solid_kit_committed' and _same(value.get('funding'), proof)
                and value.get('tick') == tick for value in fresh[:index])
        for index, event in plans)


def _missing_kit(proof: dict, record: dict, observation: str) -> bool:
    from .solid_routes import remaining
    if not _native_bound(proof, record, observation=observation):
        return False
    snapshot = record[observation]
    row = snapshot['factory']['solid_routes']['routes'][proof['route']]
    return any(snapshot.get('inventory', {}).get(item, 0) < count for item, count in remaining(row).items())


def _observable_trigger(proof: dict, reason: str, tick: int, record: dict) -> bool:
    if reason == 'kit_deadline':
        return tick >= proof['deadline_tick']
    observations = [name for name in ('state', 'after_state')
                    if record.get(name, {}).get('tick') == tick]
    if reason == 'kit_endpoint_or_layout_changed':
        return any(not (_native_bound(proof, record, observation=name)
                        or _native_bound(proof, record, paid=True, observation=name))
                   for name in observations)
    if reason == 'kit_action_budget' and proof['actions'] == solid_funding.MAX_ACTIONS:
        return any(_missing_kit(proof, record, name) for name in observations)
    # Catalog/payback recomputation and intermediate observations are not in
    # retained records. An exhausted count written by that observer is not
    # independent evidence of the trigger. Mark that window unmeasurable.
    return False


def _deferred_release(proof, record, prior_budget, budget, active_kit, previous_pending, fresh):
    """A top-level admission hold can defer cleanup, but cannot authorize work."""
    return (active_kit and previous_pending is None and prior_budget is not None
            and budget == max(2, prior_budget)
            and record.get('action') == 'observe' and record.get('verified') is False
            and record.get('outcome') in {'storage_pressure', 'quiescent', 'quiescing', 'quiescence_timeout'}
            and record.get('decision') is None and record.get('model_call') is False
            and record.get('attempt') is None and record.get('pending') is None
            and not fresh and _same(record['state'], record['after_state'])
            and (prior_budget >= 2 or any(_observable_trigger(proof, cause, record['state']['tick'], record)
                 for cause in ('kit_deadline', 'kit_endpoint_or_layout_changed'))))


def _failed_precondition(step_value: dict | None, record: dict) -> bool:
    return (step_value is not None and not _kit_step(step_value).satisfied(GameSnapshot(**record['after_state']))
            and not _kit_step(step_value).allowed(GameSnapshot(**record['after_state'])))


def _abandonment_count(proof: dict, event: dict, record: dict,
                       prior_budget: int | None, fresh: list, active_kit: bool,
                       step_value: dict | None, terminal_failure: bool = False) -> int | None:
    if prior_budget is None:
        return None
    reason, tick = event['reason'], event['tick']
    if reason == 'kit_action_budget' and active_kit:
        return None
    preceding = fresh[:next((index for index, value in enumerate(fresh) if _same(value, event)), 0)]
    failures = [value for value in preceding if value.get('kind') == 'plan_failed'
                and value.get('plan') == proof['key'] + ':kit']
    if terminal_failure and reason == 'kit_failure_budget' and len(failures) == 1:
        return prior_budget + 1
    failed = (active_kit and len(failures) == 1 and set(failures[0]) == {'kind', 'plan', 'reason', 'tick'}
              and isinstance(failures[0]['reason'], str) and bool(failures[0]['reason'])
              and _tick(failures[0]['tick']) and failures[0]['tick'] == tick
              and record.get('action') == 'observe' and record.get('verified') is False
              and (any(_observable_trigger(proof, cause, tick, record) for cause in
                       ('kit_deadline', 'kit_endpoint_or_layout_changed'))
                   or tick == record['after_state']['tick'] and _failed_precondition(step_value, record)))
    if reason != 'kit_failure_budget':
        return max(2, prior_budget) + int(failed) if _observable_trigger(proof, reason, tick, record) else None
    if failed:
        observer_floor = any(_observable_trigger(proof, cause, tick, record) for cause in
                             ('kit_deadline', 'kit_endpoint_or_layout_changed'))
        return (max(2, prior_budget) if observer_floor else prior_budget) + 1
    return prior_budget if prior_budget >= 2 and not failures else None


def _paid_growth_observed(before: dict, after: dict, proof: dict, attempts: list, now: int) -> bool:
    old, new = before.get('parts', {}), after.get('parts', {})
    added = {part: value for part, value in new.items() if part not in old}
    if not added:
        return True
    if len(added) != 1:
        return False
    part, paid = next(iter(added.items()))
    for attempt in attempts:
        if (isinstance(attempt, dict) and attempt.get('action') == 'factory_solid_build'
                and attempt.get('plan_id') == proof['key'] + ':' + part
                and attempt.get('receipt') == paid.get('receipt')
                and _tick(attempt.get('started_tick')) and attempt['started_tick'] <= now):
            validate_attempt(attempt, finished='outcome' in attempt)
            component = next((value for value in after.get('steps', []) if value.get('part') == part), None)
            if component is None:
                return False
            expected = Step('factory_solid_build', 'solid_component', costs={component['name']: 1},
                parameters={'route': proof['route'], 'layout': proof['layout'], 'part': part,
                            'receipt': paid['receipt']}, timeout_ticks=1800)
            return attempt['step_index'] == 0 and attempt['step_sha256'] == fingerprint(asdict(expected))
    return False


def _current_dispatch_attempts(record: dict, before: int, now: int, seen: set[str]) -> list:
    verified = record.get('verified') is True
    values = record.get('attempt_outcomes', []) if verified else [record.get('attempt')]
    candidates = []
    for value in values:
        if (not isinstance(value, dict) or value.get('action') != record.get('action')
                or value.get('id') in seen or value.get('origin') != 'new'
                or value.get('process_id') != record.get('process_id')
                or not _tick(value.get('started_tick')) or not before <= value['started_tick'] <= now):
            continue
        validate_attempt(value, finished=verified)
        dispatch = value['dispatch_phases'].get('dispatch', {})
        if verified:
            if (value['outcome'] != 'verified' or value['finished_tick'] != now
                    or record.get('pending') is not None or record.get('attempt') is not None
                    or dispatch.get('status') != 'returned'):
                continue
        else:
            pending = record.get('pending')
            if (not isinstance(pending, dict) or pending.get('action') != record.get('action')
                    or pending.get('started_tick') != value['started_tick']
                    or pending.get('dispatch') not in {'returned', 'ambiguous'}
                    or dispatch.get('status') != ('returned' if pending['dispatch'] == 'returned' else 'failed')):
                continue
        candidates.append(value)
    return candidates if len(candidates) == 1 else []


def _attempt_endpoint(attempt: dict, step: dict, state: dict) -> bool:
    parameters = step.get('parameters') or {}
    unit = state.get('factory', {}).get('entities', {}).get(parameters.get('role'), {}).get('unit_number')
    unit = unit if type(unit) is int and unit > 0 else None
    return (_same(attempt.get('receipt'), parameters.get('receipt'))
            and _same(attempt.get('expected_unit_number'), unit))


def _completed_dispatches(record, previous_pending, previous_attempt, seen):
    """A completion belongs to this dispatch or the exact retained pending RPC."""
    if record.get('verified') is not True or record.get('pending') is not None or record.get('attempt') is not None:
        return []
    if previous_pending is None:
        return _current_dispatch_attempts(record, record['state']['tick'], record['after_state']['tick'], seen)
    if (not isinstance(previous_attempt, dict)
            or previous_pending.get('action') != previous_attempt.get('action')
            or previous_pending.get('started_tick') != previous_attempt.get('started_tick')
            or record.get('action') not in {'verify', previous_attempt.get('action')}):
        return []
    values = [value for value in record.get('attempt_outcomes', []) if isinstance(value, dict)
        and value.get('outcome') == 'verified' and value.get('finished_tick') == record['after_state']['tick']
        and all(_same(value.get(field), previous_attempt.get(field)) for field in
                ('id', 'origin', 'process_id', 'action', 'plan_id', 'step_index', 'step_sha256',
                 'started_tick', 'expected_unit_number', 'receipt'))]
    for value in values:
        validate_attempt(value, finished=True)
        if value['dispatch_phases'].get('dispatch', {}).get('status') not in {'returned', 'failed'}:
            return []
    return values if len(values) == 1 else []


def _background_observed(saved, attempt, record, fresh):
    """Reconcile a retained craft independently of the foreground RPC."""
    from .craft_jobs import CraftJob
    if (record.get('background_job') is None) != (record.get('background_attempt') is None):
        raise ValueError('Background job and attempt must coexist')
    if saved is None:
        if attempt is not None:
            raise ValueError('Unowned background attempt')
        return None, []
    job = CraftJob.from_dict(saved)
    if attempt is None:
        raise ValueError('Missing background attempt')
    validate_attempt(attempt)
    if (attempt['action'] != 'factory_craft_job' or attempt['plan_id'] != job.plan_id
            or attempt['step_index'] != 0 or attempt['receipt'] != job.parameters['receipt']):
        raise ValueError('Background identity mismatch')
    before = GameSnapshot(**record['state'])
    after = GameSnapshot(**record['after_state'])
    complete = job.observe(before)
    dispatch_job = None if complete else job.to_dict()
    tick = before.tick
    if not complete:
        complete = job.observe(after)
        tick = after.tick
    if not complete:
        if not _same(job.to_dict(), record.get('background_job')) or not _same(attempt, record.get('background_attempt')):
            raise ValueError('Background progress mismatch')
        return dispatch_job, []
    if record.get('background_job') is not None or record.get('background_attempt') is not None:
        # Completion at the first observation can free the actor for a new job.
        # Its admission is proved separately against the new foreground plan.
        if (dispatch_job is not None or record.get('background_attempt', {}).get('id') == attempt['id']):
            raise ValueError('Completed background retained')
    events = [value for value in fresh if value.get('kind') == 'background_job_completed']
    expected = dict(kind='background_job_completed', job=job.parameters['receipt'],
                    plan=job.plan_id, outputs=job.outputs, tick=tick)
    values = [value for value in record.get('attempt_outcomes', []) if value.get('id') == attempt['id']]
    if len(events) != 1 or not _same(events[0], expected) or len(values) != 1:
        raise ValueError('Background completion evidence missing')
    value = values[0]
    validate_attempt(value, finished=True)
    if (value['outcome'] != 'verified' or value['finished_tick'] != tick
            or value['latency_seconds'] is not None
            or any(not _same(value.get(key), data) for key, data in attempt.items())):
        raise ValueError('Background completion identity changed')
    return dispatch_job, values


def _background_admitted(record, plan, index, previous_pending, previous_attempt, seen, fresh, reservations, previous_job):
    from .craft_jobs import CraftJob
    saved, attempt = record.get('background_job'), record.get('background_attempt')
    if saved is None or previous_job is not None:
        return False
    job = CraftJob.from_dict(saved)
    if len(plan.steps) != 1 or index != 0 or plan.steps[0].action != 'factory_craft_job':
        return False
    step = plan.steps[0]
    if (not isinstance(attempt, dict) or job.plan_id != plan.id or job.goal != plan.goal
            or not _same(job.parameters, step.parameters) or not _same(job.inputs, step.costs)
            or job.deadline_tick != job.started_tick + step.timeout_ticks
            or record.get('pending') is not None or record.get('attempt') is not None):
        return False
    validate_attempt(attempt)
    if (attempt['action'] != step.action or attempt['plan_id'] != plan.id or attempt['step_index'] != 0
            or attempt['step_sha256'] != fingerprint(asdict(step)) or attempt['receipt'] != job.parameters['receipt']
            or not _attempt_endpoint(attempt, asdict(step), record['state'])
            or attempt['dispatch_phases'].get('dispatch', {}).get('status') != 'returned'):
        return False
    if previous_pending is not None:
        if previous_pending.get('dispatch') != 'returned' or not _same(attempt, previous_attempt):
            return False
    elif (attempt['id'] in seen or attempt['origin'] != 'new' or attempt['process_id'] != record.get('process_id')
            or record.get('action') != step.action
            or not record['state']['tick'] <= attempt['started_tick'] <= record['after_state']['tick']
            or not _dispatch_admitted(step, record, plan.id, reservations, plan=plan)):
        return False
    if job.started_tick < attempt['started_tick'] or job.observe(GameSnapshot(**record['after_state'])):
        return False
    event = dict(kind='background_job_admitted', job=job.parameters['receipt'], plan=plan.id,
                 inputs_paid=job.inputs, outputs_locked=job.outputs, tick=record['after_state']['tick'])
    return len([value for value in fresh if _same(value, event)]) == 1


def _terminal_outcomes(record, plan, index, pending, attempt, seen, fresh, budgets, reservations, job, recovery=None):
    """An explicit rejected or yielded attempt is terminal without verification."""
    if (record.get('verified') is not False or record.get('pending') is not None
            or record.get('attempt') is not None or index >= len(plan.steps)):
        return [], False
    step = plan.steps[index]
    kinds = {'storage_preflight_rejected', 'maintenance_preflight_rejected',
             'connection_preflight_rejected', 'wait_replanned', 'wait_expired',
             'partial_transfer_reconciled', 'zero_effect_transfer_reconciled', 'rejected_transfer_reconciled'}
    values = [value for value in record.get('attempt_outcomes', [])
              if value.get('outcome') in kinds and value.get('finished_tick') == record['after_state']['tick']
              and (value.get('id') == (attempt or {}).get('id') if pending is not None else value.get('id') not in seen)
              and value.get('plan_id') == plan.id and value.get('step_index') == index
              and value.get('action') == step.action and value.get('step_sha256') == fingerprint(asdict(step))]
    if len(values) != 1:
        return [], False
    value = values[0]
    validate_attempt(value, finished=True)
    kind, now = value['outcome'], record['after_state']['tick']
    failed = [event for event in fresh if event.get('kind') == 'plan_failed' and event.get('plan') == plan.id]
    failure = (len(failed) == 1 and set(failed[0]) == {'kind', 'plan', 'reason', 'tick'}
               and isinstance(failed[0]['reason'], str) and bool(failed[0]['reason']) and failed[0]['tick'] == now
               and _budget(record.get('failure_budgets', {}), plan.id) == _budget(budgets, plan.id) + 1)
    if kind in {'partial_transfer_reconciled', 'zero_effect_transfer_reconciled', 'rejected_transfer_reconciled'}:
        if (not isinstance(pending, dict) or not isinstance(attempt, dict) or not failure
                or step.action not in {'factory_insert', 'factory_extract'} or record.get('action') != 'reconcile'
                or any(not _same(value.get(key), data) for key, data in attempt.items())):
            return [], False
        events = [event for event in fresh if event.get('kind') == kind]
        if len(events) != 1:
            return [], False
        if kind == 'rejected_transfer_reconciled':
            # The immutable initial checkpoint carries the separately verified
            # sealed-log recovery reference. Do not reopen arbitrary log paths.
            if (not isinstance(recovery, dict) or step.action != 'factory_insert'
                    or not _attempt_endpoint(attempt, asdict(step), record['state'])
                    or not _attempt_endpoint(attempt, asdict(step), record['after_state'])):
                return [], False
            expected = dict(kind=kind, attempt_id=attempt['id'], events_sha256=recovery.get('events_sha256'),
                            sequences=recovery.get('sequences'), transferred_quantity=0, tick=now)
            valid = (isinstance(expected['events_sha256'], str) and len(expected['events_sha256']) == 64
                     and all(c in '0123456789abcdef' for c in expected['events_sha256'])
                     and isinstance(expected['sequences'], list) and len(expected['sequences']) == 4
                     and all(type(n) is int and n >= 0 for n in expected['sequences'])
                     and _same(events[0], expected))
            return ([value], True) if valid else ([], False)
        from types import SimpleNamespace
        from .controller import HierarchicalLoop
        context = SimpleNamespace(memory=SimpleNamespace(pending=pending, attempt=attempt,
                                  step_index=index, reservations=reservations))
        observed = HierarchicalLoop._unacknowledged_transfer_receipt(
            context, plan, step, GameSnapshot(**record['after_state']))
        if observed is None or observed['receipt_tick'] > now:
            return [], False
        expected = dict(kind=kind, plan=plan.id, step_index=index, receipt=step.parameters['receipt'],
                        requested_quantity=step.parameters['quantity'], transferred_quantity=observed['quantity'],
                        receipt_tick=observed['receipt_tick'], attempt_id=attempt['id'], tick=now)
        valid = ((observed['quantity'] == 0) == (kind == 'zero_effect_transfer_reconciled') and _same(events[0], expected))
        return ([value], True) if valid else ([], False)
    if kind in {'wait_replanned', 'wait_expired'}:
        if (not isinstance(pending, dict) or not isinstance(attempt, dict)
                or step.action not in {'idle', 'factory_wait'} or record.get('action') != 'observe'
                or step.satisfied(GameSnapshot(**record['after_state']))
                or any(not _same(value.get(key), data) for key, data in attempt.items())):
            return [], False
        if kind == 'wait_expired':
            # The configured poll cap is not in legacy records. A retained
            # pending identity, exact failure event and increment bind closure.
            return ([value], True) if failure else ([], False)
        events = [event for event in fresh if event.get('kind') in
                  {'maintenance_required', 'passive_wait_yielded', 'background_wait_yielded'}]
        if len(events) != 1 or events[0].get('tick') != now or failed:
            return [], False
        event = events[0]
        if event['kind'] == 'maintenance_required':
            boiler = record['after_state'].get('factory', {}).get('entities', {}).get('utility:boiler', {})
            valid = (set(event) == {'kind', 'reason', 'tick'} and event['reason'] == 'boiler fuel'
                     and bool(boiler) and boiler.get('fuel', {}).get('coal', 0) < 5)
        else:
            valid = event.get('plan') == plan.id and (event['kind'] != 'background_wait_yielded' or job is not None)
            if event['kind'] == 'passive_wait_yielded':
                valid = valid and isinstance(event.get('candidates'), list) and bool(event['candidates'])
        return ([value], True) if valid else ([], False)
    if (pending is not None or value['id'] in seen or value['origin'] != 'new'
            or value['process_id'] != record.get('process_id')
            or not record['state']['tick'] <= value['started_tick'] <= now
            or not _attempt_endpoint(value, asdict(step), record['state'])
            or value['dispatch_phases'].get('dispatch', {}).get('status') != 'failed'
            or not _dispatch_admitted(step, record, plan.id, reservations, job, plan)):
        return [], False
    events = [event for event in fresh if event.get('kind') == kind]
    if (len(events) != 1 or events[0].get('attempt_id') != value['id'] or events[0].get('tick') != now):
        return [], False
    rejection = value['dispatch_phases']['dispatch'].get('error_code')
    if kind == 'connection_preflight_rejected':
        valid = (step.action == 'factory_connect' and record.get('action') == step.action and failure
                 and set(events[0]) == {'kind', 'code', 'attempt_id', 'tick'}
                 and isinstance(events[0]['code'], str)
                 and rejection == 'connection_preflight:' + events[0]['code'])
        return ([value], True) if valid else ([], False)
    valid = (record.get('action') == 'observe' and not failed and rejection == kind
             and set(events[0]) == {'kind', 'attempt_id', 'tick'})
    return ([value], False) if valid else ([], False)


def _dispatch_admitted(step: Step, record: dict, owner: str, reservations: dict, job_data=None, plan=None) -> bool:
    """Replay observable admission; missing catalog/job authority stays unknown."""
    from types import SimpleNamespace
    from . import solid_routes as routes, coal_supply as coal
    from .planning.demand import SupplyLedger
    from .craft_jobs import CraftJob
    snapshot = GameSnapshot(**record['state'])
    if record.get('ore_side_successors') is True:
        from . import successors
        projects = record.get('successor_projects')
        if not isinstance(projects, dict) or set(projects) - successors.ROLES.keys():
            return False
        for source, project in projects.items():
            successors.project_valid(project, source, snapshot.tick)
        if not successors.investment_step_allowed(projects, plan, step, snapshot):
            return False
    job = CraftJob.from_dict(job_data) if job_data is not None else None
    investment = record.get('capital_investment')
    if investment is not None and (plan is None or step.action != 'factory_gather' or step.costs
            or not _capital_gather_bound(snapshot, plan.id, (plan.materials or {}).get('capital_investment'), investment)
            or not _gather_identity_matches(record, plan.id, plan, [], snapshot.session_id, late_capital=True)):
        return False
    if (job is not None and not job.permits(step) or not step.allowed(snapshot)
            or step.action == 'factory_place' and
               str((step.parameters or {}).get('role', '')).startswith('capacity:')):
        return False
    own = (step.parameters or {}).get('route') if step.action == routes.COMMAND else None
    paid = {key: row for key, row in routes.routes(snapshot).items() if row['state'] != 'proposed'}
    held = Counter()
    for key, value in reservations.items():
        if key != owner:
            held.update(value)
    reserved = held.copy()
    for key, row in paid.items():
        if key != own:
            reserved.update(routes.remaining(row))
    # An empty forecast catalog cannot add spendable supply. Only carried stock
    # is read; machine forecasts never authorize a dispatch.
    catalog = SimpleNamespace(recipes={})
    ledger = SupplyLedger.capture(snapshot, catalog, reserved=dict(reserved), job=job)
    needed = routes.remaining(routes.routes(snapshot)[own]) if own else step.costs or {}
    if any(ledger.carried.get(item, 0) < count for item, count in needed.items()):
        return False
    if 'coal_supply' in snapshot.factory:
        rows = coal.sources(snapshot)
        network = step.action == coal.COMMAND or (step.action == routes.COMMAND and coal.is_network_route(step.parameters, snapshot))
        bill = Counter(coal.remaining_kit(rows, snapshot)) if network or snapshot.factory['coal_supply']['committed'] else Counter()
        if not network:
            bill.update(needed)
        reserved = held.copy()
        for key, row in paid.items():
            if key != own and row['source']['role'] not in {coal.role(t, 'chest') for t in rows}:
                reserved.update(routes.remaining(row))
        ledger = SupplyLedger.capture(snapshot, catalog, reserved=dict(reserved), job=job)
        if any(ledger.carried.get(item, 0) < count for item, count in bill.items()):
            return False
    return True


def _dispatch_crossed_deadline(record: dict, before: int, deadline: int, now: int,
                               seen: set[str], plan: dict | None, index: int,
                               reservations: dict, job_data=None) -> bool:
    from .skills import Plan
    if not isinstance(plan, dict) or 'steps' not in plan:
        return False
    owned = Plan.from_dict(plan)
    index = owned.next_step(GameSnapshot(**record['state']), index)
    if index >= len(owned.steps):
        return False
    step = owned.steps[index]
    candidates = _current_dispatch_attempts(record, before, now, seen)
    decision = record.get('decision')
    return (len(candidates) == 1 and candidates[0]['started_tick'] < deadline
            and candidates[0]['plan_id'] == owned.id and candidates[0]['step_index'] == index
            and candidates[0]['step_sha256'] == fingerprint(asdict(step))
            and _attempt_endpoint(candidates[0], asdict(step), record['state'])
            and (decision is None or isinstance(decision, dict) and decision.get('plan_id') == owned.id)
            and _dispatch_admitted(step, record, owned.id, reservations, job_data, owned))


def _initial_history_state(events: list[dict], working: dict | None, budgets: dict) -> bool:
    # A bounded ring may begin mid-project. Its first proof anchors that
    # suffix, but all following transitions and its final ownership must agree.
    state = None
    last_tick = -1
    abandoned = set()
    for index, event in enumerate(events):
        proof = event['funding']
        if event['tick'] < last_tick:
            return False
        last_tick = event['tick']
        if event['kind'] == 'solid_kit_committed':
            if proof['key'] in abandoned:
                return False
            if index and (state is None and proof['actions'] != 1 or state is not None and (
                    not _same(_identity(state), _identity(proof)) or proof['actions'] != state['actions'] + 1)):
                return False
            state = proof
        else:
            if event['kind'] == 'solid_kit_abandoned':
                count = _budget(budgets, proof['key'] + ':kit')
                if count is None or count < 2:
                    return False
                abandoned.add(proof['key'])
            if index and not _same(state, proof):
                return False
            state = None
    return not events or _same(state, working)


def _kit_clear_observed(record, proof, step_value, previous_pending, previous_attempt, seen):
    if record.get('verified') is not True or not _kit_step(step_value).satisfied(GameSnapshot(**record['after_state'])):
        return False
    key = proof['key'] + ':kit'
    now = record['after_state']['tick']
    if record.get('action') == 'verify' and previous_pending is None:
        decision = record.get('decision')
        return (record.get('pending') is None and record.get('attempt') is None
                and (decision is None or isinstance(decision, dict) and decision.get('plan_id') == key))
    values = _completed_dispatches(record, previous_pending, previous_attempt, seen)
    return (len(values) == 1 and values[0].get('plan_id') == key and values[0].get('step_index') == 0
            and values[0].get('step_sha256') == fingerprint(step_value)
            and _attempt_endpoint(values[0], step_value, record['state']))


def _goal_clears(target, previous, active, record, fresh, pending):
    from .planning.goals import GOALS, completed, goal_order
    events = [(index, value) for index, value in enumerate(fresh)
              if value.get('kind') in {'goal_completed', 'goal_activated'}]
    if not events:
        return previous, active, False, False
    if pending is not None and record.get('verified') is not True:
        raise ValueError('Goal change cannot clear an unresolved pending action')
    order = goal_order(target)
    goals, current = deepcopy(previous), active
    snapshots = [GameSnapshot(**record[label]) for label in ('state', 'after_state')]
    foreground = next((index for index, value in enumerate(fresh)
                       if value.get('kind') in {'plan_committed', 'step_verified', 'plan_failed'}), len(fresh))
    clear_before = clear_after = False
    before_goal = active
    for index, event in events:
        goal, tick = event.get('goal'), event.get('tick')
        if goal not in order or not _tick(tick):
            raise ValueError('Unobserved goal transition')
        if event['kind'] == 'goal_completed':
            if (set(event) != {'kind', 'goal', 'tick', 'world_kind'} or goal in goals
                    or not all(key in goals for key in GOALS[goal].prerequisites)
                    or not any(snapshot.tick == tick and snapshot.world_kind == event['world_kind']
                               and completed(goal, snapshot) for snapshot in snapshots)):
                raise ValueError('Goal completion predicate missing')
            goals[goal] = tick
        else:
            expected = next((key for key in order if key not in goals), None)
            if (set(event) != {'kind', 'goal', 'tick'} or target in goals or goal != expected or goal == current
                    or not any(snapshot.tick == tick for snapshot in snapshots)):
                raise ValueError('Goal activation does not follow completion')
            current = goal
        if pending is None and index < foreground and tick == record['state']['tick']:
            clear_before = clear_before or target in goals or current != active
            before_goal = current
            if target in goals and foreground < len(fresh):
                raise ValueError('Foreground work follows a completed target')
        else:
            clear_after = clear_after or target in goals or current != before_goal
    if not _same(goals, record.get('completed_goals')) or not _same(current, record.get('goal')):
        raise ValueError('Goal record differs from transitions')
    return goals, current, clear_before, clear_after


def _coal_bill_release(state, snapshot, budgets, reserved, job, inputs):
    from .planning.catalog import Catalog

    data = inputs['catalog']
    if (not isinstance(data, dict) or set(data) != {'recipes', 'technologies', 'version', 'hand_categories'}
            or not isinstance(data['version'], str) or not data['version'].startswith('2.0.')
            or not isinstance(data['hand_categories'], dict)
            or not isinstance(data['recipes'], dict) or len(data['recipes']) > coal_funding.MAX_BILL_RECIPES
            or not isinstance(data['technologies'], dict) or len(data['technologies']) > 10000
            or any(not isinstance(name, str) or _budget(budgets, name) is None for name in budgets)):
        raise ValueError('Invalid coal bill inputs')
    # Replay even a failed expansion (e.g. a cycle). A missing proof or a
    # decoding error is never itself evidence that the catalog was unavailable.
    catalog = Catalog(**data, machines={})
    if not _same(coal_funding.bill_catalog_inputs(state['kit'], catalog, snapshot.researched or []), data):
        raise ValueError('Unrelated coal catalog entries')
    reason = coal_funding.bill_release_reason(state, snapshot, catalog, reserved=reserved,
                                             job=job, failures=budgets)
    if reason is None:
        raise ValueError('No coal bill release at this observation')
    return dict(kind='coal_kit_abandoned', key=state['key'], reason=reason, tick=snapshot.tick,
                inputs_sha256=solid_funding.digest(inputs))


def _coal_observation(state, observation, budgets, active_id, pending, reservations, job, inputs=None):
    """Return the release proved by a native observation, before any plan failure."""
    from . import coal_supply
    from .craft_jobs import CraftJob

    snapshot = GameSnapshot(**observation)
    rows = coal_supply.sources(snapshot)
    supply = snapshot.factory['coal_supply']
    coal_funding.validate_state(state, snapshot.tick, supply['targets'])
    if any(not coal_supply.current(row, snapshot) for row in rows.values()):
        raise ValueError('Coal ownership is not current')
    key = state['key']
    if supply['committed']:
        if (pending != coal_supply.COMMAND
                or not all(coal_supply.reconciles(saved, rows[target]) for target, saved in state['bundle'].items())):
            raise ValueError('Coal handoff changed bundle')
        return dict(kind='coal_kit_paid_handoff', key=key, tick=snapshot.tick)

    # Only carried stock contributes to holds. The replayed reservations
    # already exclude the unpaid kit's own holds.
    reserved = _observed_reservations(snapshot, reservations, exclude=active_id if pending else None)
    job = CraftJob.from_dict(job) if job else None
    held = coal_funding.held_stock(snapshot, SimpleNamespace(recipes={}), state['kit'], reserved, job)
    if any(held.get(item, 0) < count for item, count in state['held'].items()):
        raise ValueError('Coal kit lost held stock')
    state['held'] = held
    if pending:
        return None
    if not coal_funding.bound(state, rows):
        reason = 'kit_bundle_changed'
    elif snapshot.tick >= state['deadline_tick']:
        reason = 'kit_deadline'
    elif budgets.get(key, 0) >= 2:
        reason = 'kit_failure_budget'
    elif coal_funding.build_budget_exhausted(rows, budgets):
        reason = 'kit_build_failure_budget'
    elif state['actions'] >= coal_funding.MAX_ACTIONS and active_id is None and held != state['kit']:
        reason = 'kit_action_budget'
    elif inputs is not None:
        return _coal_bill_release(state, snapshot, budgets, reserved, job, inputs)
    else:
        return None
    return dict(kind='coal_kit_abandoned', key=key, reason=reason, tick=snapshot.tick)


def _coal_transitions(state, record, fresh, budgets, active_id, pending, reservations, job, seen):
    """Replay coal events in controller order, freezing the lock and counts at compilation."""
    from .skills import Plan

    commits = [event for event in fresh if event.get('kind') == 'plan_committed']
    commit = commits[0] if commits else None
    definition = (commit or {}).get('definition') or {}
    acquiring = (coal_funding.MARKER in (definition.get('materials') or {})
                 or definition.get('id', '').startswith('coal-kit:'))
    events = [event for event in fresh if isinstance(event.get('kind'), str)
              and event['kind'].startswith('coal_kit_')]
    inputs = record.get('coal_kit_evidence', {}).get('release_inputs')
    if inputs is not None:
        if (not isinstance(inputs, dict) or inputs.get('stage') not in {'observe', 'pre_dispatch_observe'}
                or set(inputs) != ({'stage', 'catalog'} if inputs['stage'] == 'observe'
                                   else {'stage', 'catalog', 'observation'})
                or pending is not None or not any(e.get('kind') == 'coal_kit_abandoned' for e in events)):
            raise ValueError('Unexpected coal release evidence')
    if state is None and not events and not acquiring:
        return None, False, budgets, None
    if record.get('coal_supply_fault') or record.get('solid_route_fault'):
        if events or commits:
            raise ValueError('Cannot establish coal release across an ownership fault')
        return state, state is not None, budgets, None

    key = state['key'] if state is not None else definition.get('id')
    count = _budget(budgets, key)
    if count is None:
        raise ValueError('Missing coal failure budget')
    state = deepcopy(state)
    expected = []
    first = None
    selection_budgets = budgets
    predispatch = inputs is not None and inputs['stage'] == 'pre_dispatch_observe'
    if state is not None:
        first = _coal_observation(state, record['state'], budgets, active_id,
                                  (pending or {}).get('action'), reservations, job,
                                  None if predispatch else inputs)
        if first is not None:
            if first['kind'] == 'coal_kit_paid_handoff':
                state = None
            else:
                if count >= 2:
                    first = None  # Already exhausted projects release silently.
                count = max(2, count)
                selection_budgets = {**budgets, key: count}
                if active_id != key:
                    state = None
            if first is not None:
                expected.append(first)

    locked = state is not None
    if acquiring:
        plan = Plan.from_dict(definition)
        snapshot = GameSnapshot(**record['state'])
        if (record.get('coal_kit_policy') is not True or job is not None or pending is not None
                or plan.id != key or count >= 2):
            raise ValueError('Coal acquisition is locked')
        if state is None:
            expected.append(dict(kind='coal_kit_committed', key=key, tick=snapshot.tick))
            state = coal_funding.start(plan, snapshot, SimpleNamespace(recipes={}),
                                       _observed_reservations(snapshot, reservations))
        else:
            state['actions'] += 1
        coal_funding.validate_state(state, snapshot.tick, snapshot.factory['coal_supply']['targets'])
        coal_funding.validate_active(state, plan, snapshot.tick, plan.goal)
        if not _same(plan.materials[coal_funding.MARKER]['observed_tick'], snapshot.tick):
            raise ValueError('Stale coal acquisition')

    if commit:
        expected.append(commit)
        active_id = commit['plan']
    if state is not None:
        # A post-dispatch observation can hand off the bundle while the build
        # is pending. Abandonment must precede dispatch or await reconciliation.
        action = (pending or {}).get('action') or record.get('action')
        now = record['after_state']['tick']
        attempts = (_current_dispatch_attempts(record, record['state']['tick'], now, seen)
                    if pending is None and (predispatch or now >= state['deadline_tick']) else [])
        if predispatch:
            observation = inputs['observation']
            supply = observation['factory']['coal_supply']
            before = record['state']
            if (active_id is None or observation['session_id'] != before['session_id']
                    or any(not _same(supply[k], before['factory']['coal_supply'][k])
                           for k in ('actor_index', 'surface_index', 'force_index', 'targets'))
                    or not _tick(observation['tick']) or not before['tick'] <= observation['tick'] <= now):
                raise ValueError('Coal pre-dispatch observation changed ownership')
            if attempts:
                if (attempts[0]['plan_id'] != active_id or attempts[0]['started_tick'] != observation['tick']
                        or active_id == key):
                    raise ValueError('Coal release does not match dispatch')
            elif (action not in {'observe', 'verify'} or not _same(
                    observation, coal_funding.bill_observation(GameSnapshot(**record['after_state'])))):
                raise ValueError('Missing coal pre-dispatch observation')
            later = _coal_observation(state, observation, selection_budgets, active_id,
                                      None, reservations, job, inputs)
        elif (attempts and attempts[0]['plan_id'] == active_id
                and attempts[0]['started_tick'] >= state['deadline_tick']):
            # The attempt anchors the pre-dispatch observation even when the
            # post-action record has advanced beyond the deadline.
            later = dict(kind='coal_kit_abandoned', key=key, reason='kit_deadline',
                         tick=attempts[0]['started_tick'])
        else:
            later = _coal_observation(state, record['after_state'], selection_budgets, active_id,
                                      None if action in {'observe', 'verify'} else action, reservations, job)
        if later is not None and (later['kind'] == 'coal_kit_paid_handoff' or count < 2):
            expected.append(later)
            if later['kind'] == 'coal_kit_paid_handoff':
                state = None
            else:
                count = 2
                if active_id != key:
                    state = None

    # An active acquisition stays owned until _clear_plan. Its precondition
    # failure charges a separate attempt after the observer sets the floor.
    failures = [e for e in fresh if e.get('kind') == 'plan_failed' and e.get('plan') == key]
    if failures and (active_id != key or len(failures) != 1):
        raise ValueError('Unowned coal failure')
    expected.extend(failures)
    observed = [e for e in fresh if e in events or e in commits or e in failures]
    if inputs is not None and not any('inputs_sha256' in event for event in expected):
        raise ValueError('Unused coal release inputs')
    if not _same(observed, expected) or _budget(record['failure_budgets'], key) != count + len(failures):
        raise ValueError('Coal events or failure budget disagree with observations')
    return state, locked, selection_budgets, first


def _capital_transition(investment, state):
    """Match the first observation. Production completes before the deadline check."""
    from .planning import capital

    if investment is None:
        return None
    tick = state['tick']
    capital.validate_state(investment, tick)
    spec = investment['spec']
    unit = investment['unit_number']
    baseline = investment['products_baseline']
    entity = state['factory'].get('entities', {}).get(spec['role'])
    expiry = None
    if _tick(tick) and tick >= investment['deadline_tick']:
        expiry = dict(kind='capital_abandoned', key=spec['key'], reason='bounded_investment_deadline',
                      unit_number=unit, tick=tick)
    # At ordinary selection there is no pending placement to bind a new unit.
    if unit is None:
        return expiry if entity is None else None
    if (not isinstance(entity, dict) or entity.get('name') != spec['machine']
            or not _same(entity.get('unit_number'), unit)):
        return None
    if entity.get('recipe') != spec['recipe']:
        return expiry if baseline is None else None
    finished = entity.get('products_finished')
    if finished is None:
        return expiry  # Missing telemetry leaves the bounded wait in force.
    if type(finished) is not int or finished < (baseline or 0):
        return None
    if baseline is None:
        return expiry
    output = entity.get('output', {}).get(spec['item'], 0)
    if type(output) not in (int, float) or not math.isfinite(output) or output < 0:
        return None
    if finished == baseline or output == 0:
        return expiry
    return dict(kind='capital_completed', key=spec['key'], unit_number=unit,
                recipe=spec['recipe'], products_finished=finished, output=output, tick=tick)


def _capital_deadline_matches(expected, events, record, memory):
    """Only the idle capital frontier can abandon an investment before selection."""
    from .capital_controller import _unresolved_work

    if expected is None or not _same(events, [expected]):
        return False
    snapshot = GameSnapshot(**record['state'])
    key = expected['key']
    retained = record.get('capital_investment')
    return (memory.target == memory.active_goal == 'rocket_launch'
            and record.get('factory_scheduling', 'ready-work') == 'ready-work'
            and _same(snapshot.factory.get('crafting_queue'), 0)
            and not _unresolved_work(memory, snapshot)
            and _budget(memory.failures, key) in (0, 1)
            and _budget(record.get('failure_budgets'), key) == 2
            and (retained is None or retained['spec']['key'] != key))


def funding_history_issues(initial: dict, rows: list[dict], final: dict) -> list[str]:
    """Check retained kit ownership and every observed transition, without I/O.

    Only fixed issue labels escape this function.  Never emit keys, paths, raw
    records or arbitrary exception text.  Missing funding evidence is unknown,
    not permission to silently clear or invent an optional-capital lock.
    """
    issues: set[str] = set()
    try:
        policy = initial.get('solid_science_policy') is True
        enabled = policy or initial.get('solid_funding') is not None or final.get('solid_funding') is not None
        enabled = enabled or any('solid_funding' in row or 'solid_funding_schema' in row
                                 or _funding_events(row.get('history', [])) for row in rows)
        if not enabled:
            return []
        if policy and any('solid_funding' not in checkpoint for checkpoint in (initial, final)):
            issues.add('solid_funding_checkpoint_field_missing')
        if policy and 'pending' not in initial:
            issues.add('solid_funding_pending_evidence_missing')
        if not rows:
            return ['solid_funding_records_missing']
        intents = initial.get('solid_intents', [])
        previous_tick = initial.get('last_tick')
        if not _tick(previous_tick):
            return ['solid_funding_initial_tick_invalid']
        working = deepcopy(initial.get('solid_funding'))
        bindings = deepcopy(initial.get('solid_funding_catalogs', {}))
        solid_funding.validate_catalog_declarations(bindings, previous_tick)
        final_bindings = final.get('solid_funding_catalogs', {})
        solid_funding.validate_catalog_declarations(final_bindings, final['last_tick'])
        if any(not _same(value, final_bindings.get(key)) for key, value in bindings.items()):
            issues.add('solid_funding_final_catalog_declaration_mismatch')
        if any(key not in bindings for key in final_bindings):
            # Retained observations do not carry an independently anchored
            # runtime catalog from which to derive a new declaration. A new
            # project requires a separately captured baseline, not a final
            # checkpoint that declares its own future acquisition authority.
            issues.add('solid_funding_new_catalog_declaration_unproven')
        if working is not None:
            solid_funding.validate_state(working, previous_tick, intents)
            if working['key'] in bindings and bindings[working['key']]['observed_tick'] > working['started_tick']:
                issues.add('solid_funding_catalog_declared_after_start')
        # The ring repeats old events. Seed it from the initial checkpoint and
        # process new event values only once. Hash storage is bounded by input
        # record count (already bounded by the parent analyzer's byte limits).
        seen = set()
        initial_events = _funding_events(initial.get('history', []))
        for event in initial_events:
            _validate_transition(event, 0, previous_tick, intents)
            proof = event['funding']
            if proof['key'] in bindings and bindings[proof['key']]['observed_tick'] > proof['started_tick']:
                issues.add('solid_funding_catalog_declared_after_start')
            seen.add(hashlib.sha256(_encoded(event)).digest())
        if not _initial_history_state(initial_events, working, initial.get('failures', {})):
            issues.add('solid_funding_initial_history_mismatch')
        previous_budgets = initial.get('failures', {})
        previous_pending = initial.get('pending')
        previous_attempt = initial.get('attempt')
        recovery = deepcopy(initial.get('transfer_recovery'))
        successor_projects = deepcopy(initial.get('successor_projects', {}))
        successor_enabled = initial.get('successor_schema') == 1
        if policy and successor_enabled:
            from . import successors
            if not isinstance(successor_projects, dict):
                return ['solid_funding_initial_successor_state_invalid']
            for source, project in successor_projects.items():
                successors.project_valid(project, source, previous_tick)
        completed_goals = deepcopy(initial.get('completed_goals', {}))
        active_goal = initial.get('active_goal')
        background_job = deepcopy(initial.get('background_job'))
        background_attempt = deepcopy(initial.get('background_attempt'))
        background_step = initial.get('background_step')
        previous_routes = initial.get('solid_commitments', {})
        from .memory import CampaignMemory, ordinary_history
        previous_history = initial.get('history', [])
        previous_status = initial.get('status')
        previous_capital = initial.get('capital_investment')
        coal_state = deepcopy(initial.get('coal_funding')) if policy else None
        coal_policy = policy and initial.get('coal_kit_policy') is True
        if coal_policy and any('coal_funding' not in checkpoint for checkpoint in (initial, final)):
            issues.add('solid_funding_checkpoint_field_missing')
        if coal_state is not None:
            coal_funding.validate_state(coal_state, previous_tick, initial['coal_targets'])
        # Records expose only the last eight events. Replay the checkpoint's
        # ordinary ring so receipts survive until the controller evicts them.
        replay_memory = CampaignMemory(initial.get('session_id'), initial.get('target'),
                                       history=ordinary_history(previous_history))
        reservations = deepcopy(initial.get('reservations', {}))
        outcomes = deepcopy(initial.get('attempt_outcomes', []))
        ordinary_plan = deepcopy(initial.get('active_plan')) if policy else None
        ordinary_index = initial.get('step_index', 0)
        seen_attempts = {value['id'] for value in initial.get('attempt_outcomes', [])
                         if isinstance(value, dict) and isinstance(value.get('id'), str)}
        if isinstance(background_attempt, dict) and isinstance(background_attempt.get('id'), str):
            seen_attempts.add(background_attempt['id'])
        if isinstance(previous_attempt, dict) and isinstance(previous_attempt.get('id'), str):
            seen_attempts.add(previous_attempt['id'])
        active_kit = (working is not None and isinstance(initial.get('active_plan'), dict)
                      and initial['active_plan'].get('id') == working['key'] + ':kit')
        active_step = initial['active_plan']['steps'][0] if active_kit else None
        if active_kit:
            ordinary_plan = None
        if any(value.get('kind') == 'plan_committed' and (
                not _tick(value.get('tick')) or value['tick'] > previous_tick)
               for value in previous_history):
            issues.add('solid_funding_plan_history_invalid')
        for record in rows:
            if policy and 'pending' not in record:
                issues.add('solid_funding_pending_evidence_missing')
            now = record.get('after_state', {}).get('tick')
            if not _tick(now) or now < previous_tick:
                issues.add('solid_funding_record_tick_invalid')
                continue
            if type(record.get('solid_funding_schema')) is not int or record.get('solid_funding_schema') != SCHEMA:
                issues.add('solid_funding_schema_missing_or_invalid')
            if 'solid_funding' not in record:
                issues.add('solid_funding_record_missing')
            current = record.get('solid_funding')
            if current is not None:
                if record.get('capital_investment') is not None:
                    issues.add('solid_funding_capital_conflict')
                try:
                    solid_funding.validate_state(current, now, intents)
                except (ValueError, TypeError, KeyError, AttributeError):
                    issues.add('solid_funding_record_invalid')
                    continue
            if policy and (successor_enabled or record.get('ore_side_successors') is True):
                # The capture has no independently replayed successor lifecycle.
                # A fixed initial binding can prove its kit gate; changed projects
                # require a fresh baseline rather than self-declared release.
                if (not successor_enabled or record.get('ore_side_successors') is not True
                        or not _same(successor_projects, record.get('successor_projects'))):
                    issues.add('solid_funding_successor_transition_unproven')
            current_budgets = record.get('failure_budgets', {})
            before_tick = record.get('state', {}).get('tick')
            history = record.get('history', [])
            _funding_events(history)  # Validate before inspecting common events.
            fresh = _new_history(previous_history, history)
            dispatch_job, background_completed = _background_observed(
                background_job, background_attempt, record, fresh) if policy else (None, [])
            # dispatch_job is still set if the job finished only on the
            # later observation, even when both observations share a tick.
            completed_before_selection = bool(background_completed) and dispatch_job is None
            if completed_before_selection:
                outcomes = (outcomes + deepcopy(background_completed))[-64:]
            completed_goals, active_goal, goal_clear_before, goal_clear_after = _goal_clears(
                initial.get('target'), completed_goals, active_goal, record, fresh, previous_pending) if policy else (
                completed_goals, active_goal, False, False)
            coal_locked = coal_state is not None
            coal_release = None
            selection_budgets = previous_budgets
            if policy:
                try:
                    if coal_policy and not (record.get('coal_supply_fault') or record.get('solid_route_fault')):
                        for observation in (record['state'], record['after_state']):
                            supply = observation['factory']['coal_supply']
                            epoch = {k: supply[k] for k in ('actor_index', 'surface_index', 'force_index')}
                            if (not _same(epoch, initial.get('coal_epoch'))
                                    or not _same(supply['targets'], initial['coal_targets'])):
                                raise ValueError('Coal observer changed ownership')
                    coal_state, coal_locked, selection_budgets, coal_release = _coal_transitions(
                        coal_state, record, fresh, previous_budgets, (ordinary_plan or {}).get('id'),
                        previous_pending, reservations, dispatch_job, seen_attempts)
                except (KeyError, TypeError, ValueError, AttributeError, IndexError):
                    issues.add('solid_funding_coal_transition_unproven')
            if goal_clear_before:
                if ordinary_plan is not None:
                    reservations.pop(ordinary_plan.get('id'), None)
                    ordinary_plan = None
                if active_kit:
                    reservations.pop(working['key'] + ':kit', None)
                    active_kit = False
            kit_terminal, kit_terminal_clear = [], False
            if active_kit and working is not None and active_step is not None:
                from .skills import Plan
                retained_kit = Plan(working['key'] + ':kit', 'rocket_launch', 'Retained kit', (_kit_step(active_step),))
                kit_terminal, kit_terminal_clear = _terminal_outcomes(record, retained_kit, 0, previous_pending,
                    previous_attempt, seen_attempts, fresh, previous_budgets, reservations, dispatch_job, recovery)
            selected_kits = {value.get('key') for value in fresh if value.get('kind') == 'solid_kit_committed'}
            ordinary_commits = [value for value in fresh if value.get('kind') == 'plan_committed'
                                and policy and value.get('plan') not in selected_kits]
            selection_memory = None
            partial_gather = False
            # Only fresh recovery-specific events override the preceding status.
            # Running Jev selections also persist a blocked_recovery_attempt.
            blocked_selection = any(entry.get('kind') in {
                'blocked_decision_reevaluation_consumed', 'legacy_capability_block_resumed'}
                for entry in fresh)
            # Apply observation and goal events before freezing the ring.
            # The plan commit itself can evict an already used receipt.
            precompile = {'goal_completed', 'goal_activated'}
            before_selection = fresh[:fresh.index(ordinary_commits[0])] if ordinary_commits else []
            capital_at_selection = previous_capital
            if coal_release is not None:
                precompile.add(coal_release['kind'])
            if ordinary_commits:
                transition = _capital_transition(previous_capital, record['state'])
                capital_completed = transition is not None and transition['kind'] == 'capital_completed'
                early = [event for event in before_selection if event.get('kind') == 'capital_completed']
                if capital_completed and _same(early, [transition]):
                    precompile.add('capital_completed')
                elif early or capital_completed:
                    issues.add('solid_funding_capital_completion_unproven')
            if completed_before_selection:
                precompile.add('background_job_completed')
            if working is not None:
                precompile.update({'solid_kit_abandoned', 'solid_kit_paid_handoff'})
            if policy and any(e.get('kind') == 'background_gather_settled'
                              or 'settlement_sha256' in e for e in fresh):
                from .planning.background_gather import settlement_matches

                settlements = [e for e in fresh if e.get('kind') == 'background_gather_settled']
                receipts = [e for e in fresh if e.get('kind') == 'gather_partial_progress']
                replay_memory.active_goal = active_goal
                replay_memory.attempt_outcomes = outcomes
                if (len(settlements) != 1 or len(receipts) != 1
                        or fresh.index(settlements[0]) + 1 != fresh.index(receipts[0])
                        or not settlement_matches(replay_memory, GameSnapshot(**record['state']),
                                                  record.get('code_revision'), previous_attempt,
                                                  settlements[0], receipts[0])):
                    issues.add('solid_funding_partial_gather_unreconciled')
            for entry in fresh:
                kind = entry.get('kind')
                if (ordinary_commits and selection_memory is None
                        and (kind not in precompile or entry.get('tick') != before_tick)):
                    selection_memory = SimpleNamespace(history=replay_memory.history,
                        session_id=replay_memory.session_id,
                        status='blocked' if blocked_selection else previous_status,
                        target=initial.get('target'), active_goal=active_goal, failures=selection_budgets,
                        pending=previous_pending, attempt=previous_attempt, attempt_outcomes=outcomes,
                        transfer_recovery=recovery,
                        background_job=dispatch_job,
                        background_attempt=None if completed_before_selection else background_attempt,
                        background_step=None if completed_before_selection else background_step)
                    # The deadline check follows compilation but precedes scheduling.
                    # Freeze gather receipts before the abandonment can evict one.
                    abandoned = [e for e in before_selection if e.get('kind') == 'capital_abandoned']
                    if abandoned:
                        if (kind == 'capital_abandoned'
                                and _capital_deadline_matches(transition, abandoned, record, selection_memory)):
                            selection_budgets = {**selection_budgets, entry['key']: 2}
                            capital_at_selection = None
                        else:
                            issues.add('solid_funding_capital_abandonment_unproven')
                if entry == coal_release and selection_memory is not None:
                    issues.add('solid_funding_coal_transition_unproven')
                if kind == 'capital_completed' and kind in precompile:
                    if selection_memory is not None:
                        issues.add('solid_funding_capital_completion_unproven')
                        continue
                    capital_at_selection = None
                if (policy and kind == 'background_job_completed'
                        and (not background_completed or completed_before_selection and selection_memory is not None)):
                    issues.add('solid_funding_background_completion_unproven')
                    continue
                if policy and kind == 'gather_partial_progress':
                    partial_gather = _partial_gather_reconciled(
                        entry, record, fresh, ordinary_plan, ordinary_index,
                        previous_pending, previous_attempt)
                    if not partial_gather:
                        issues.add('solid_funding_partial_gather_unreconciled')
                        continue
                if kind != 'paid_duplicate_selection_reconciled':
                    replay_memory.event(**entry)
            if any(value.get('kind') == 'plan_committed' and (
                    not _tick(value.get('tick')) or value['tick'] > now) for value in history):
                issues.add('solid_funding_plan_history_invalid')
            prior = deepcopy(working)
            action_budget_due = (prior is not None and prior['actions'] == solid_funding.MAX_ACTIONS
                                 and previous_pending is None and not active_kit
                                 and _missing_kit(prior, record, 'state'))
            prior_unbound = (prior is not None and previous_pending is None
                             and not (_native_bound(prior, record, observation='state')
                                      or _native_bound(prior, record, paid=True, observation='state')))
            unbound_released = False
            handoff_due = (working is not None and previous_pending is None
                           and _native_bound(working, record, paid=True, observation='state'))
            handed_off = False
            new_commits = 0
            committed_proof = None
            # The observer can release funding before an ordinary selection.
            # Replay only those transitions, leaving later dispatch failures out.
            funding_at_selection = working
            abandoned_keys: set[str] = set()
            for event in _funding_events(record.get('history', [])):
                event_digest = hashlib.sha256(_encoded(event)).digest()
                if event_digest in seen:
                    continue
                seen.add(event_digest)
                kind = event['kind']
                proof = event.get('funding')
                event_tick = event.get('tick')
                try:
                    _validate_transition(event, previous_tick, now, intents, new=True)
                except (ValueError, TypeError, KeyError, AttributeError):
                    issues.add('solid_funding_transition_invalid')
                    continue
                if kind == 'solid_kit_committed':
                    # A controller step selects at most one new kit plan. Old
                    # ring entries were skipped above and do not use this slot.
                    new_commits += 1
                    if new_commits > 1:
                        issues.add('solid_funding_multiple_commits_in_record')
                        continue
                    starting = working is None
                    prior_budget = _budget(previous_budgets, proof['key'] + ':kit')
                    if (starting and (proof['actions'] != 1 or proof['started_tick'] != event_tick
                                      or proof['deadline_tick'] != event_tick + solid_funding.MAX_TICKS)
                            or not starting and (not _same(_identity(working), _identity(proof))
                                                 or proof['actions'] != working['actions'] + 1)
                            or prior_budget is None or prior_budget >= 2
                            or not _project_budget_open(proof['key'], previous_budgets, event['step'])
                            or previous_pending is not None
                            or dispatch_job is not None or record.get('background_job') is not None
                            or active_kit
                            or ordinary_plan is not None or ordinary_commits
                            or proof['key'] in abandoned_keys
                            or not _tick(before_tick) or event_tick != before_tick
                            or event_tick >= proof['deadline_tick']
                            or not _kit_plan_observed(proof, record, before_tick, fresh, seen_attempts,
                                                     previous_budgets, reservations, outcomes, bindings)
                            or not _native_bound(proof, record, observation='state')):
                        issues.add('solid_funding_commit_not_reconciled')
                    else:
                        working = deepcopy(proof)
                        committed_proof = proof
                        active_kit = True
                        active_step = event['step']
                else:
                    if working is None or not _same(working, proof):
                        issues.add('solid_funding_release_proof_mismatch')
                        continue
                    released_before_selection = event in before_selection
                    if kind == 'solid_kit_abandoned':
                        count = _budget(current_budgets, event['key'])
                        reason = event.get('reason')
                        if (count is None or count < 2 or not isinstance(reason, str)
                                or not 0 < len(reason) <= 128 or not _tick(before_tick)
                                or event_tick < before_tick
                                or released_before_selection and event_tick != before_tick):
                            issues.add('solid_funding_abandonment_not_reconciled')
                            continue
                        # A release already required by the first observation
                        # cannot be moved past an ordinary commit at the same tick.
                        if (ordinary_commits and not released_before_selection
                                and (prior_unbound or action_budget_due or before_tick >= proof['deadline_tick'])):
                            issues.add('solid_funding_abandonment_not_reconciled')
                        expected_count = _abandonment_count(proof, event, record,
                                _budget(previous_budgets, event['key']), fresh, active_kit, active_step,
                                kit_terminal_clear and _same(prior, proof))
                        if expected_count is None:
                            issues.add('solid_funding_abandonment_trigger_unproven')
                        elif count != expected_count:
                            issues.add('solid_funding_abandonment_budget_mismatch')
                        elif released_before_selection:
                            selection_budgets = {**selection_budgets, event['key']: expected_count}
                        # Later events cannot reuse the pre-record budget after
                        # this transition established that the project is spent.
                        abandoned_keys.add(proof['key'])
                        if prior_unbound and _same(prior, proof) and event_tick == before_tick:
                            unbound_released = True
                    else:
                        if (new_commits or previous_pending is not None
                                or not _tick(before_tick) or event_tick != before_tick
                                or not _native_bound(proof, record, paid=True, observation='state')):
                            issues.add('solid_funding_paid_handoff_not_observed')
                            continue
                        handed_off = True
                    working = None
                    if released_before_selection:
                        funding_at_selection = None
            if ordinary_commits:
                if ordinary_plan is not None or active_kit or previous_pending is not None or len(ordinary_commits) != 1:
                    issues.add('solid_funding_ordinary_plan_replaced')
                event = ordinary_commits[0]
                count = _budget(selection_budgets, event.get('plan'))
                if count is None or count >= 2:
                    issues.add('solid_funding_ordinary_budget_exhausted')
                if (set(event) - {'background_gather_boundary'} != {'kind', 'plan', 'source', 'tick', 'definition'}
                        or not isinstance(event.get('source'), str)
                        or not _tick(event.get('tick')) or event['tick'] != before_tick
                        or not _selection_matches(record, event.get('plan'), event.get('source'))):
                    issues.add('solid_funding_ordinary_selection_unproven')
                diagnostics = record.get('planning_diagnostics')
                if (not isinstance(diagnostics, dict)
                        or ('background_gather_boundary' in event)
                        != ('background_gather_boundary' in diagnostics)
                        or ('background_gather_boundary' in event
                            and not _same(event['background_gather_boundary'],
                                          diagnostics['background_gather_boundary']))):
                    issues.add('solid_funding_ordinary_frontier_unproven')
                if not isinstance(event.get('definition'), dict) or not _ordinary_frontier_matches(
                        record, event['definition'], selection_budgets,
                        initial.get('connection_failure_attribution', {}),
                        final.get('connection_failure_attribution', {}), funding_at_selection,
                        selection_memory=selection_memory,
                        capital_at_selection=capital_at_selection,
                        committed=bool(capital_at_selection or coal_locked or reservations or dispatch_job or recovery
                                       or _has_route_commitments(initial))):
                    issues.add('solid_funding_ordinary_frontier_unproven')
                ordinary_plan = deepcopy(event.get('definition'))
                ordinary_index = 0
                if not isinstance(ordinary_plan, dict) or ordinary_plan.get('id') != event.get('plan'):
                    issues.add('solid_funding_ordinary_plan_definition_missing')
                    ordinary_plan = {'id': event.get('plan')}
            if handoff_due and not handed_off:
                issues.add('solid_funding_paid_handoff_missing')
            deferred_release = (current is not None and _same(prior, current) and _deferred_release(
                current, record, _budget(previous_budgets, current['key'] + ':kit'),
                _budget(current_budgets, current['key'] + ':kit'), active_kit, previous_pending, fresh))
            if prior_unbound and not unbound_released and not deferred_release:
                issues.add('solid_funding_initial_proposal_not_reconciled')
            if not _same(working, current):
                issues.add('solid_funding_record_history_mismatch')
            payment_proofs = {value['route']: value for value in (prior, working, current, committed_proof)
                              if value is not None}
            if policy:
                for observed in (previous_routes, record['state']['factory'].get('solid_routes', {}).get('routes', {}),
                                 record['after_state']['factory'].get('solid_routes', {}).get('routes', {})):
                    for route_key, route_row in observed.items():
                        if route_row.get('parts'):
                            payment_proofs.setdefault(route_key, {'route': route_key, 'key': solid_funding.project_key(route_row), 'layout': route_row['layout']})
            for payment_proof in payment_proofs.values():
                route = payment_proof['route']
                before_routes = record.get('state', {}).get('factory', {}).get('solid_routes', {}).get('routes', {})
                after_routes = record.get('after_state', {}).get('factory', {}).get('solid_routes', {}).get('routes', {})
                carried = []
                if (isinstance(previous_pending, dict) and isinstance(previous_attempt, dict)
                        and previous_pending.get('action') == previous_attempt.get('action') == 'factory_solid_build'
                        and previous_pending.get('started_tick') == previous_attempt.get('started_tick')):
                    validate_attempt(previous_attempt)
                    carried = [previous_attempt]
                if not _paid_growth_observed(previous_routes.get(route, {}), before_routes.get(route, {}),
                                             payment_proof, carried, before_tick):
                    issues.add('solid_funding_paid_prefix_without_dispatch')
                dispatched = list(carried)
                if record.get('action') == 'factory_solid_build':
                    current_attempts = _current_dispatch_attempts(record, before_tick, now, seen_attempts)
                    if not current_attempts:
                        issues.add('solid_funding_paid_dispatch_not_reconciled')
                    dispatched.extend(current_attempts)
                if not _paid_growth_observed(before_routes.get(route, {}), after_routes.get(route, {}),
                                             payment_proof, dispatched, now):
                    issues.add('solid_funding_paid_prefix_without_dispatch')
            # A receipt may clear pending only after the observer's funding
            # reconciliation was deferred. Retaining the lock across that
            # boundary is safe; payment alone must not silently release it.
            if current is not None and not deferred_release and not (_native_bound(current, record)
                                            or _native_bound(current, record, paid=True)):
                issues.add('solid_funding_owned_proposal_not_observed')
            if current is not None:
                budget = _budget(current_budgets, current['key'] + ':kit')
                prior_budget = _budget(previous_budgets, current['key'] + ':kit')
                failures = [value for value in fresh if value.get('kind') == 'plan_failed'
                            and value.get('plan') == current['key'] + ':kit']
                failed_once = (active_kit and prior_budget == 0 and budget == 1
                    and len(failures) == 1 and set(failures[0]) == {'kind', 'plan', 'reason', 'tick'}
                    and isinstance(failures[0]['reason'], str) and bool(failures[0]['reason'])
                    and _tick(failures[0]['tick']) and failures[0]['tick'] == now
                    and record.get('action') == 'observe' and record.get('verified') is False
                    and previous_pending is None and record.get('pending') is None
                    and record.get('attempt') is None and active_step is not None
                    and _failed_precondition(active_step, record))
                failed_once = failed_once or (kit_terminal_clear and prior_budget == 0 and budget == 1)
                if (budget is None or budget >= 2) and not deferred_release:
                    issues.add('solid_funding_retained_budget_exhausted')
                if budget != prior_budget and not failed_once and not deferred_release:
                    issues.add('solid_funding_retained_budget_change_unproven')
                if failures and not failed_once:
                    issues.add('solid_funding_failed_plan_not_reconciled')
                if failed_once:
                    active_kit = False
                    reservations.pop(current['key'] + ':kit', None)
                if action_budget_due and prior['key'] not in abandoned_keys:
                    issues.add('solid_funding_action_budget_release_missing')
                if (not deferred_release and previous_pending is None and _tick(before_tick)
                        and (before_tick >= current['deadline_tick']
                             or now >= current['deadline_tick'] and not _dispatch_crossed_deadline(
                                 record, before_tick, current['deadline_tick'], now, seen_attempts,
                                 ({'id': current['key'] + ':kit', 'goal': 'rocket_launch',
                                   'description': 'Retained kit', 'steps': [active_step]}
                                  if active_kit and active_step is not None else ordinary_plan),
                                 0 if active_kit else ordinary_index, reservations, dispatch_job))):
                    issues.add('solid_funding_expired_state_retained')
            if not policy and (current is not None or working is not None
                               or _funding_events(record.get('history', []))):
                issues.add('solid_funding_disabled_policy_has_state')
            if (policy and previous_pending is None and active_kit and active_step is not None
                    and _current_dispatch_attempts(record, before_tick, now, seen_attempts)
                    and not _dispatch_admitted(_kit_step(active_step), record,
                                               current['key'] + ':kit', reservations, dispatch_job)):
                issues.add('solid_funding_kit_admission_unproven')
            if (active_kit and current is not None and active_step is not None
                    and previous_pending is None and record.get('pending') is not None):
                candidates = _current_dispatch_attempts(record, before_tick, now, seen_attempts)
                if (len(candidates) == 1 and candidates[0]['plan_id'] == current['key'] + ':kit'
                        and candidates[0]['step_index'] == 0
                        and candidates[0]['step_sha256'] == fingerprint(active_step)
                        and _attempt_endpoint(candidates[0], active_step, record['state'])):
                    reservations[current['key'] + ':kit'] = deepcopy(active_step.get('costs') or {})
                else:
                    issues.add('solid_funding_kit_pending_unproven')
            completed = _completed_dispatches(record, previous_pending, previous_attempt, seen_attempts)
            proven_outcomes = [*background_completed, *kit_terminal]
            if active_kit and current is not None and active_step is not None:
                from .skills import Plan
                kit = Plan(current['key'] + ':kit', 'rocket_launch', 'Retained kit', (_kit_step(active_step),))
                terminal, _ = _terminal_outcomes(record, kit, 0, previous_pending, previous_attempt,
                    seen_attempts, fresh, previous_budgets, reservations, dispatch_job, recovery)
                proven_outcomes.extend(terminal)
                if terminal:
                    reservations[current['key'] + ':kit'] = deepcopy(active_step.get('costs') or {})
            if current is None:
                active_kit = False
            elif active_kit and active_step is not None and _kit_clear_observed(
                    record, current, active_step, previous_pending, previous_attempt, seen_attempts):
                proven_outcomes.extend(completed)
                active_kit = False
                reservations.pop(current['key'] + ':kit', None)
            admitted_background = False
            if isinstance(ordinary_plan, dict) and 'steps' in ordinary_plan:
                from .skills import Plan
                plan = Plan.from_dict(ordinary_plan)
                snapshot = GameSnapshot(**record['after_state'])
                candidate_index = (plan.next_step(GameSnapshot(**record['state']), ordinary_index)
                                   if previous_pending is None else ordinary_index)
                step = plan.steps[candidate_index] if candidate_index < len(plan.steps) else None
                attempts_now = [record.get('attempt'), *record.get('attempt_outcomes', [])]
                if (previous_pending is None and step is not None and any(isinstance(value, dict)
                        and value.get('id') not in seen_attempts and value.get('plan_id') == plan.id
                        for value in attempts_now)
                        and not _solid_build_admitted(record, plan, step, reservations, outcomes, bindings,
                                                       prior, previous_budgets, dispatch_job)):
                    issues.add('solid_funding_build_admission_unproven')
                verified = [value for value in completed if value.get('plan_id') == plan.id
                    and step is not None and value.get('step_index') == candidate_index and value.get('action') == step.action
                    and value.get('step_sha256') == fingerprint(asdict(step))
                    and _attempt_endpoint(value, asdict(step), record['state']) and step.satisfied(snapshot)
                    and (previous_pending is not None or _dispatch_admitted(step, record, plan.id, reservations, dispatch_job, plan))]
                if len(verified) == 1:
                    verification_events = [value for value in fresh
                        if value.get('kind') == 'step_verified' and value.get('plan') == plan.id]
                    if (len(verification_events) != 1
                            or set(verification_events[0]) != {'kind', 'plan', 'action', 'tick'}
                            or verification_events[0]['action'] != step.action
                            or not _tick(verification_events[0]['tick'])
                            or verification_events[0]['tick'] != verified[0]['finished_tick']):
                        issues.add('solid_funding_ordinary_verification_unproven')
                    proven_outcomes.extend(verified)
                    ordinary_index = candidate_index + 1
                    reservations.pop(plan.id, None)
                elif previous_pending is None and record.get('pending') is not None and step is not None:
                    prepared = [e for e in fresh if e.get('kind') == 'background_gather_prepared']
                    if prepared and record['pending'].get('dispatch') == 'ambiguous':
                        # Ambiguous dispatch records the fresh pre-RPC observation as after_state.
                        from .planning.background_gather import dispatch_binding
                        replay_memory.active_goal = active_goal
                        binding = dispatch_binding(replay_memory, snapshot, record.get('code_revision'),
                                                   ordinary_plan, record.get('attempt'))
                        if not _same(prepared, [binding]):
                            issues.add('solid_funding_pending_admission_unproven')
                    dispatched = _current_dispatch_attempts(record, before_tick, now, seen_attempts)
                    if (len(dispatched) == 1 and dispatched[0].get('plan_id') == plan.id
                            and dispatched[0].get('step_index') == candidate_index
                            and dispatched[0].get('step_sha256') == fingerprint(asdict(step))
                            and _attempt_endpoint(dispatched[0], asdict(step), record['state'])
                            and _dispatch_admitted(step, record, plan.id, reservations, dispatch_job, plan)):
                        ordinary_index = candidate_index
                        reservations[plan.id] = deepcopy(step.costs or {})
                    else:
                        issues.add('solid_funding_pending_admission_unproven')
                terminal, terminal_clear = _terminal_outcomes(record, plan, candidate_index, previous_pending,
                    previous_attempt, seen_attempts, fresh, previous_budgets, reservations, dispatch_job, recovery)
                proven_outcomes.extend(terminal)
                if terminal and not terminal_clear:
                    reservations[plan.id] = deepcopy(step.costs or {})
                admitted_background = _background_admitted(record, plan, candidate_index, previous_pending,
                    previous_attempt, seen_attempts, fresh, reservations,
                    None if background_completed else background_job)
                failures = [value for value in fresh if value.get('kind') == 'plan_failed' and value.get('plan') == plan.id]
                prior_count = _budget(previous_budgets, plan.id)
                coal_abandoned = (coal_state is not None and coal_state['key'] == plan.id
                                and any(e.get('kind') == 'coal_kit_abandoned' for e in fresh))
                if coal_abandoned:
                    prior_count = 2
                failed = (len(failures) == 1 and set(failures[0]) == {'kind', 'plan', 'reason', 'tick'}
                    and isinstance(failures[0]['reason'], str) and bool(failures[0]['reason'])
                    and _tick(failures[0]['tick']) and failures[0]['tick'] == now
                    and prior_count is not None and _budget(current_budgets, plan.id) == prior_count + 1
                    and record.get('verified') is False and record.get('pending') is None and record.get('attempt') is None
                    and step is not None and not step.satisfied(snapshot)
                    and (partial_gather or previous_pending is None and record.get('action') == 'observe'
                         and (coal_abandoned or not step.allowed(snapshot))))
                if failures and not failed and not terminal_clear:
                    issues.add('solid_funding_ordinary_failure_unproven')
                if (len(verified) == 1 and ordinary_index == len(plan.steps) or record.get('action') == 'verify'
                        and record.get('verified') is True and previous_pending is None
                        and record.get('pending') is None and record.get('attempt') is None
                        and all(step.satisfied(snapshot) for step in plan.steps[ordinary_index:])):
                    reservations.pop(plan.id, None)
                    ordinary_plan = None
                elif failed or terminal_clear or admitted_background:
                    reservations.pop(plan.id, None)
                    ordinary_plan = None
            if any(value.get('outcome') == 'rejected_transfer_reconciled' for value in proven_outcomes):
                recovery = None
            if goal_clear_after:
                if ordinary_plan is not None:
                    reservations.pop(ordinary_plan.get('id'), None)
                    ordinary_plan = None
                if active_kit:
                    reservations.pop(current['key'] + ':kit', None)
                    active_kit = False
            if (coal_state is not None and ordinary_plan is None and record.get('pending') is None
                    and record.get('status') != 'uncertain' and current_budgets.get(coal_state['key'], 0) >= 2):
                coal_state = None
            if policy and (background_job is None or background_completed) and record.get('background_job') is not None:
                if not admitted_background:
                    issues.add('solid_funding_background_admission_unproven')
            for value in record.get('attempt_outcomes', []):
                if isinstance(value, dict) and not any(previous.get('id') == value.get('id') for previous in outcomes):
                    if policy and not any(_same(value, candidate) for candidate in proven_outcomes):
                        # Even nonservice outcomes evict samples from the bounded
                        # payback ring. Unproven insertions cannot change it.
                        issues.add('solid_funding_service_outcome_without_dispatch'
                            if value.get('action') in {'factory_extract', 'factory_insert'} else
                            'solid_funding_outcome_without_dispatch')
                        continue
                    outcomes.append(deepcopy(value))
            outcomes = outcomes[-64:]
            if policy and not _same(outcomes[-8:], record.get('attempt_outcomes', [])):
                issues.add('solid_funding_record_outcome_history_mismatch')
            for value in [record.get('attempt'), record.get('background_attempt'), *record.get('attempt_outcomes', [])]:
                if isinstance(value, dict) and isinstance(value.get('id'), str):
                    seen_attempts.add(value['id'])
            background_job = deepcopy(record.get('background_job'))
            background_attempt = deepcopy(record.get('background_attempt'))
            background_step = record.get('background_step')
            previous_tick = now
            previous_budgets = current_budgets
            previous_pending = record.get('pending')
            previous_attempt = record.get('attempt')
            previous_routes = record.get('after_state', {}).get('factory', {}).get('solid_routes', {}).get('routes', {})
            previous_history = history
            previous_status = record.get('status')
            previous_capital = record.get('capital_investment')
        if policy and (not _same(initial.get('successor_schema'), final.get('successor_schema'))
                       or not _same(successor_projects, final.get('successor_projects', {}))):
            issues.add('solid_funding_final_successor_mismatch')
        if policy and not _same(coal_state, final.get('coal_funding')):
            issues.add('solid_funding_final_coal_mismatch')
        if policy and not _same(recovery, final.get('transfer_recovery')):
            issues.add('solid_funding_final_transfer_recovery_mismatch')
        if policy and (not _same(background_job, final.get('background_job'))
                       or not _same(background_attempt, final.get('background_attempt'))):
            issues.add('solid_funding_final_background_mismatch')
        if policy and not _same(outcomes, final.get('attempt_outcomes', [])):
            issues.add('solid_funding_final_outcome_history_mismatch')
        final_active = (working is not None and isinstance(final.get('active_plan'), dict)
                        and final['active_plan'].get('id') == working['key'] + ':kit')
        if final_active != active_kit:
            issues.add('solid_funding_final_active_plan_mismatch')
        if policy and not final_active and not _same(ordinary_plan, final.get('active_plan')):
            issues.add('solid_funding_final_ordinary_plan_mismatch')
        if ordinary_plan is not None and not _same(ordinary_index, final.get('step_index')):
            issues.add('solid_funding_final_ordinary_progress_mismatch')
        if policy:
            replay_boundary_events = [
                event for event in ordinary_history(replay_memory.history)
                if event.get('kind') == 'plan_committed' and 'background_gather_boundary' in event
            ]
            final_boundary_events = [
                event for event in ordinary_history(final.get('history', []))
                if event.get('kind') == 'plan_committed' and 'background_gather_boundary' in event
            ]
            if not _same(replay_boundary_events, final_boundary_events):
                issues.add('solid_funding_final_history_record_mismatch')
        final_events = _funding_events(final.get('history', []))
        if not _same(final.get('history', [])[-8:], rows[-1].get('history', [])):
            issues.add('solid_funding_final_history_record_mismatch')
        for event in final_events:
            _validate_transition(event, 0, final['last_tick'], intents)
            if hashlib.sha256(_encoded(event)).digest() not in seen:
                issues.add('solid_funding_final_history_unobserved')
        if not _initial_history_state(final_events, final.get('solid_funding'), final.get('failures', {})):
            issues.add('solid_funding_final_history_mismatch')
        if not _same(working, final.get('solid_funding')) or not _same(
                rows[-1].get('solid_funding'), final.get('solid_funding')):
            issues.add('solid_funding_final_checkpoint_mismatch')
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, IndexError):
        issues.add('solid_funding_evidence_invalid')
    return sorted(issues)
