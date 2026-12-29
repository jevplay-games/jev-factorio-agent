"""Commit small same-cell service sequences using existing verified transfers."""
from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from dataclasses import replace

from .fuel_service import coal_capacity
from .service_policy import ServiceBudget, carried_stock, finite_number

TRANSFER_ACTIONS = {'factory_insert', 'factory_extract'}


def service_visit(planner, plan, *, max_steps: int = 3):
    """Group only already feasible transfers; do not spend forecast collections.

    The ordinary controller persists and verifies each step, and checks fresh
    stock before dispatch. A lost acknowledgment does not replay the visit.
    Background work remains single-step under its existing lock contract.
    """
    if type(max_steps) is not int or not 1 <= max_steps <= 4:
        raise ValueError('Invalid service visit budget')
    snapshot = planner.snapshot
    if ((plan.materials or {}).get('capital_investment')
            or (plan.materials or {}).get('collection_only_lookahead')
            or planner.goal != 'rocket_launch' or len(plan.steps) != 1
            or plan.steps[0].action not in TRANSFER_ACTIONS
            or snapshot.factory.get('crafting_queue', 0)
            or not getattr(planner, 'allow_service_visits', True)):
        return plan
    first = plan.steps[0]
    entities = snapshot.factory.get('entities', {})
    role = first.parameters['role']
    cell = {role}
    source = role
    cell_row = {}
    for row in snapshot.factory.get('output_buffers', {}).get('sources', {}).values():
        group = {row['source'], row.get('chest_role', '')}
        group.update(p['role'] for p in row.get('parts', {}).values())
        if (row.get('state') == 'proposed' and not row.get('parts')
                and row.get('chest_role') not in entities
                and row.get('chest_role') != row['source']):
            group.discard(row.get('chest_role'))
        if role in group:
            cell, source = group - {''}, row['source']
            cell_row = row
            break
    producer = entities.get(source, {})
    recipe = planner.catalog.recipes.get(producer.get('recipe', ''), {})
    view = deepcopy(snapshot)
    spendable = carried_stock(planner)
    admitted_stock = dict(spendable)
    # A new reservation-aware ledger can invalidate a previous visit even if
    # this attempt cannot append a step, or cannot fund the first transfer.
    admissions = getattr(snapshot, '_paid_service_admissions', {})
    admission_costs = getattr(snapshot, '_paid_service_admission_costs', {})
    if isinstance(admissions, dict) and isinstance(admission_costs, dict):
        stale = [key for key, value in admissions.items()
                 if value.get('marker', {}).get('first_role') == role
                 and key in admission_costs
                 and any(count > spendable.get(item, 0)
                         for item, count in admission_costs[key].items())]
        for key in stale:
            admissions.pop(key, None)
            admission_costs.pop(key, None)
    steps, signatures = [], set()
    budget = ServiceBudget(planner, first, cell)
    if budget.other_emergency:
        if getattr(snapshot, '_campaign_diagnostics', False):
            budget.rejections['other_cell_emergency'] += 1
            return replace(plan, materials={**(plan.materials or {}), 'service_visit': {
                **budget.summary(), 'steps': 1, 'unit_numbers': [entities[role]['unit_number']]}})
        return plan

    def native_unit(target):
        unit = entities.get(target, {}).get('unit_number')
        return unit if type(unit) is int and unit > 0 else None

    def add(step):
        parameters = step.parameters or {}
        if step.action not in TRANSFER_ACTIONS or parameters.get('role') not in cell:
            budget.rejections['outside_service_cell'] += 1
            return
        unit = native_unit(parameters['role'])
        identity = ('unit', unit) if unit is not None else ('role', parameters['role'])
        signature = step.action, identity, parameters['item']
        if signature in signatures or len(steps) >= max_steps:
            budget.rejections['duplicate_or_step_budget'] += 1
            return
        costs = step.costs or {}
        if any(count > spendable.get(item, 0) for item, count in costs.items()):
            budget.rejections['carried_stock_or_reservation'] += 1
            return
        # Fresh preconditions will still be rechecked by the real dispatcher.
        if not step.allowed(view) or step.satisfied(view):
            budget.rejections['fresh_precondition_or_already_satisfied'] += 1
            return
        if steps and not budget.admit(step):
            return
        steps.append(step)
        signatures.add(signature)
        for item, count in costs.items():
            spendable[item] = spendable.get(item, 0) - count
            view.inventory[item] = view.inventory.get(item, 0) - count
        # A collection is not made available for spending by later steps.
        machine = view.factory['entities'][parameters['role']]
        section = 'output' if step.action == 'factory_extract' else 'input'
        item, count = parameters['item'], parameters['quantity']
        if item == 'coal' and step.action == 'factory_insert':
            section = 'fuel'
        stock = machine.setdefault(section, {})
        stock[item] = max(0, stock.get(item, 0) + (-count if step.action == 'factory_extract' else count))

    add(first)
    if not steps:
        return plan
    # Science packs already carried can service one lab in one committed visit.
    # Keep the selected first transfer unchanged, including a one-pack tail.
    if source == 'utility:lab':
        for row in budget.science:
            item = row['item']
            count = min(row['amount'], spendable.get(item, 0),
                        max(0, planner.catalog.stack_sizes.get(item, 200)
                            - view.factory['entities'][source].get('input', {}).get(item, 0)))
            if count > 0:
                add(planner._transfer(source, item, count).steps[0])
    # A missing or contradictory cell identity might alias any burner
    # in the cell. Do not guess which inventory an optional refill would affect.
    burners = {}
    unknown_burner = False
    declarations = [(part.get('role'), part.get('unit_number'))
                    for part in cell_row.get('parts', {}).values()]
    if cell_row:
        declarations.append((cell_row['source'], cell_row.get('source_unit')))
    for target, declared_unit in declarations:
        if (type(declared_unit) is not int or declared_unit <= 0
                or native_unit(target) != declared_unit):
            unknown_burner = True
    for target in cell:
        machine = entities.get(target, {})
        unit = native_unit(target)
        if unit is None:
            unknown_burner = True
            continue
        name = machine.get('name', '')
        fuel = machine.get('fuel', {})
        count = fuel.get('coal', 0) if isinstance(fuel, dict) else None
        burners.setdefault(unit, []).append((name, count))

    for target in sorted(cell):
        machine = entities.get(target, {})
        name = machine.get('name', '')
        if not (planner.catalog.machines.get(name, {}).get('burner') or name in {
                'boiler', 'burner-inserter', 'burner-mining-drill'}):
            continue
        unit = native_unit(target)
        readings = burners.get(unit, [])
        if (unknown_burner or not readings
                or any(reading != readings[0] for reading in readings)
                or any(not finite_number(count) or count < 0
                       for _, count in readings)):
            budget.rejections['ambiguous_fuel_identity_or_reading'] += 1
            continue
        low, maximum = (2, 5) if name in {'burner-inserter', 'burner-mining-drill'} else (5, 50)
        fuel = machine.get('fuel', {}).get('coal', 0)
        if fuel < low and spendable.get('coal', 0):
            try:
                capacity = coal_capacity(machine.get('fuel_insertable'))
            except ValueError:
                continue
            count = min(maximum - fuel, spendable['coal'])
            if capacity is not None:
                count = min(count, capacity)
            if count:
                add(planner._transfer(target, 'coal', count).steps[0])
    # Feed only real carried solids for an already configured dedicated recipe.
    # Route ownership guards reject hand-feeding an automated input cell.
    for ingredient in recipe.get('ingredients', []):
        if ingredient.get('type') != 'item':
            continue
        item, each = ingredient['name'], ingredient['amount']
        target = planner.targets.get(item, 0)
        if item in {'iron-ore', 'copper-ore', 'stone'}:
            target = max(target, min(20 * each, spendable.get(item, 0)))
        buffered = view.factory['entities'][source].get('input', {}).get(item, 0)
        need = max(0, math.ceil(target - buffered - (each if producer.get('crafting') else 0)))
        # Use observed free stack space; consumption can only increase it.
        stack_size = planner.catalog.stack_sizes.get(item, 200)
        free_stack = max(0, stack_size - buffered)
        count = min(200, need, spendable.get(item, 0), free_stack)
        if count:
            add(planner._transfer(source, item, count).steps[0])
    # Collect only a batch that the active planner already considers ready.
    for product in recipe.get('products', []):
        if len(steps) >= max_steps:
            break
        item = product['name']
        desired = max(planner.targets.get(item, 0), getattr(planner, 'demands', {}).get(item, 0))
        if not desired:
            continue
        try:
            pickup = planner._need(item, desired)
        except (ValueError, KeyError):
            continue
        if pickup and pickup.steps[0].action == 'factory_extract':
            add(pickup.steps[0])
    diagnostics = {**budget.summary(), **({'step_budget_exhausted': True}
                   if len(steps) >= max_steps else {})}
    if len(steps) == 1:
        if getattr(snapshot, '_campaign_diagnostics', False):
            return replace(plan, materials={**(plan.materials or {}), 'service_visit': {
                **diagnostics, 'steps': 1, 'unit_numbers': [entities[role].get('unit_number')]}})
        return plan
    identity = [{k: v for k, v in s.parameters.items() if k != 'receipt'}
                | {'action': s.action} for s in steps]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]
    result = replace(plan, id=f'service:{source}:{digest}', steps=tuple(steps),
                   materials={**(plan.materials or {}), 'service_visit': {
                       **diagnostics, 'steps': len(steps),
                       'unit_numbers': [entities[s.parameters['role']].get('unit_number') for s in steps],
                       'paid_stock_now': {item: admitted_stock[item] for item in sorted(
                           {item for step in steps for item in (step.costs or {})})}}},
                   description=f'Service {source} in {len(steps)} individually verified transfers. '
                               + plan.description)

    # Private, snapshot-local admission evidence is not reconstructed from a
    # serialized annotation. It records this planner's actual carried ledger.
    admissions = getattr(snapshot, '_paid_service_admissions', {})
    if not isinstance(admissions, dict) or len(admissions) > 16:
        admissions = {}
    # A newer admission at this cell supersedes the earlier ledger budget,
    # including when reservations change without a new native observation.
    admissions = {key: value for key, value in admissions.items()
                  if value.get('marker', {}).get('first_role') != role}
    admission_costs = getattr(snapshot, '_paid_service_admission_costs', {})
    if not isinstance(admission_costs, dict):
        admission_costs = {}
    admission_costs = {key: value for key, value in admission_costs.items() if key in admissions}
    costs = {}
    for step in steps:
        for item, count in (step.costs or {}).items():
            costs[item] = costs.get(item, 0) + count
    admission_costs[result.id] = costs
    snapshot._paid_service_admission_costs = admission_costs
    admissions[result.id] = {'identity': (snapshot.session_id, snapshot.tick),
                             'marker': deepcopy(result.materials['service_visit'])}
    snapshot._paid_service_admissions = admissions
    return result
