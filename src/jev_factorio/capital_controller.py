"""Durable capital intent over the existing single, write-ahead dispatcher.

This module never dispatches, replays, clears pending work, or grants inventory.
Only selected plans acquire intent; inspecting candidates is not a commitment.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import math

from .planning import capital
from .planning.ready_work import ReadyWorkPlanner
from .planning.decision_support import candidate_evidence
from .planning.demand import SupplyAliasConflict
from .skills import Plan, Step


def enabled(loop):
    return loop.factory_scheduling == 'ready-work' and loop.catalog is not None and loop.target == 'rocket_launch'


def _available(loop, spec, snapshot):
    keys = capital.failure_keys(loop.catalog, spec, snapshot.researched or [])
    return (keys is not None and spec['role'] not in snapshot.factory.get('entities', {})
            and all(loop.memory.failures.get(key, 0) < 2 for key in keys))


def commit(loop, plan, snapshot):
    marker = (plan.materials or {}).get(capital.MARKER)
    if not marker:
        return
    if not enabled(loop) or set(marker) != {'spec', 'stage', 'observed_tick'} or marker['stage'] not in capital.STAGES:
        raise ValueError('Unsupported capital commitment')
    spec = marker['spec']
    capital.validate_spec(spec, loop.catalog, snapshot.researched or [])
    state = loop.memory.capital_investment
    if state is None:
        if (not _available(loop, spec, snapshot) or loop.memory.pending
                or getattr(loop.memory, 'background_job', None)
                or getattr(loop.memory, 'solid_funding', None) is not None
                or getattr(loop.memory, 'coal_funding', None) is not None):
            raise ValueError('Cannot start capital commitment at this boundary')
        state = {'spec': deepcopy(spec), 'stage': marker['stage'], 'started_tick': snapshot.tick,
                 'deadline_tick': snapshot.tick + min(capital.MAX_INVESTMENT_TICKS,
                                                    max(7200, spec['investment_ticks'] * 4)),
                 'unit_number': None, 'products_baseline': None, 'unpaid': True}
        loop.memory.capital_investment = state
        loop.memory.event('capital_committed', spec=deepcopy(spec), tick=snapshot.tick)
        loop._trace.emit('capital_committed', {'spec': spec, 'tick': snapshot.tick})
    if not capital.matches(plan, state):
        raise ValueError('Conflicting capital commitment')
    if state['stage'] != marker['stage']:
        loop.memory.event('capital_stage', key=spec['key'], stage=marker['stage'], tick=snapshot.tick)
    state['stage'] = marker['stage']


def fresh_unpaid_allowed(loop, plan, step, snapshot, *, before_transfer_rpc=False):
    """Requalify only new, unspent intent, against the exact selected action."""
    state = loop.memory.capital_investment
    cleared = before_transfer_rpc and (loop.memory.attempt or {}).get('cleared_capital_unpaid')
    if not state or not (state.get('unpaid') or cleared) or not capital.matches(plan, state):
        return True
    # Ambiguous work owns its reconciliation, even for a provisional intent.
    if _unresolved_work(loop.memory, snapshot, before_transfer_rpc=before_transfer_rpc):
        return None
    if not snapshot.factory.get('research'):
        return False
    try:
        planner = getattr(loop, 'planner_type', ReadyWorkPlanner)(loop.catalog, snapshot, 'rocket_launch')
        for candidate in capital.offers(planner):
            spec = candidate.materials[capital.MARKER]['spec']
            if spec['key'] != state['spec']['key'] or len(candidate.steps) != 1:
                continue
            proposed = candidate.steps[0]
            if proposed.action == 'factory_craft' and step.action == 'factory_craft_job':
                receipt = (step.parameters or {}).get('receipt')
                if not isinstance(receipt, str) or not receipt:
                    continue
                proposed = replace(proposed, action='factory_craft_job', effect='craft_job_complete',
                                   parameters={**proposed.parameters, 'receipt': receipt})
            if _same_planned_step(proposed, step):
                return True
    except (ValueError, KeyError, TypeError):
        return False
    return False


def _same_planned_step(proposed, selected):
    """Ignore only the clock component of recognized planner receipts."""
    if proposed.action in {'factory_extract', 'factory_insert', 'factory_buffer_build',
                           'factory_input_build', 'factory_outpost_build'} and proposed.action == selected.action:
        def normalized(step):
            parameters = step.parameters or {}
            receipt = parameters.get('receipt')
            if step.action in {'factory_extract', 'factory_insert'}:
                suffix = f":{step.action}:{parameters.get('role')}:{parameters.get('item')}"
                prefix = ''
            elif step.action == 'factory_buffer_build':
                if not isinstance(receipt, str) or not receipt.startswith('buffer:'):
                    return None
                parts = receipt.split(':')
                if (len(parts) != 4 or not parts[2].isascii() or not parts[2].isdecimal()
                        or int(parts[2]) < 1 or parts[3] != parameters.get('part')):
                    return None
                prefix, suffix = 'buffer:', f':{parts[2]}:{parts[3]}'
            else:
                layout, part = parameters.get('layout'), parameters.get('part')
                if not isinstance(layout, str) or not layout or not isinstance(part, str) or not part:
                    return None
                prefix, suffix = '', f':{layout}:{part}'
            if not isinstance(receipt, str) or not receipt.endswith(suffix):
                return None
            tick = receipt[len(prefix):-len(suffix)]
            if not tick or not tick.isascii() or not tick.isdecimal():
                return None
            return replace(step, parameters={**parameters, 'receipt': prefix + suffix})
        first, second = normalized(proposed), normalized(selected)
        if first is not None and second is not None:
            return first == second
    return proposed == selected


def observe(loop, snapshot):
    """Bind only our pending placement, then require native counter AND output."""
    loop._capital_deadline_snapshot = snapshot
    state = loop.memory.capital_investment
    if state is None:
        return
    try:
        capital.validate_state(state, snapshot.tick)
        if not enabled(loop):
            raise ValueError('Active capital intent requires the ready-work controller')
        spec = state['spec']
        capital.validate_spec(spec, loop.catalog, snapshot.researched or [])
        entity = snapshot.factory.get('entities', {}).get(spec['role'])
        if entity is None:
            if state['unit_number'] is not None:
                raise ValueError('Owned capital producer disappeared')
            return
        unit = entity.get('unit_number')
        if type(unit) is not int or unit <= 0 or entity.get('name') != spec['machine']:
            raise ValueError('Capital producer identity invalid')
        if state['unit_number'] is None:
            plan = Plan.from_dict(loop.memory.active_plan) if loop.memory.active_plan else None
            step = plan.steps[loop.memory.step_index] if plan else None
            if (not plan or not capital.matches(plan, state) or not loop.memory.pending
                    or step.action != 'factory_place' or step.parameters.get('role') != spec['role']
                    or step.parameters.get('name') != spec['machine'] or not step.satisfied(snapshot)):
                raise ValueError('Untracked producer cannot satisfy capital placement')
            state['unit_number'] = unit
            loop.memory.event('capital_machine_bound', key=spec['key'], unit_number=unit, tick=snapshot.tick)
        elif state['unit_number'] != unit:
            raise ValueError('Owned capital producer was replaced')
        recipe = entity.get('recipe', '')
        if state['products_baseline'] is not None and recipe != spec['recipe']:
            raise ValueError('Capital producer recipe changed')
        if recipe != spec['recipe']:
            return
        finished = entity.get('products_finished')
        if finished is None:
            return  # Missing telemetry is not completion; bounded wait remains in force.
        if type(finished) is not int or finished < 0:
            raise ValueError('Invalid capital production counter')
        if state['products_baseline'] is None:
            state['products_baseline'] = finished
            return
        if finished < state['products_baseline']:
            raise ValueError('Capital production counter regressed')
        output = entity.get('output', {}).get(spec['item'], 0)
        if type(output) not in {int, float} or not math.isfinite(output) or output < 0:
            raise ValueError('Invalid capital output')
        if finished > state['products_baseline'] and output > 0:
            evidence = {'key': spec['key'], 'unit_number': unit, 'recipe': recipe,
                        'products_finished': finished, 'output': output, 'tick': snapshot.tick}
            loop.memory.event('capital_completed', **evidence)
            loop._trace.emit('capital_completed', evidence)
            loop.memory.capital_investment = None
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        loop._capital_fault = True
        loop.memory.status = 'uncertain'
        loop.memory.reason = str(error) + '; preserve capital intent and pending work'


def fail(loop, plan):
    """Bound an optional investment after two reconciled failures of the same step."""
    state = loop.memory.capital_investment
    if not state or not capital.matches(plan, state):
        return
    snapshot = getattr(loop, '_capital_deadline_snapshot', None)
    if _unresolved_work(loop.memory, snapshot):
        return
    if snapshot is not None and snapshot.tick >= state['deadline_tick']:
        abandon(loop, 'bounded_investment_deadline')
        loop._capital_deadline_expired_tick = snapshot.tick
    elif loop.memory.failures.get(plan.id, 0) >= 2:
        abandon(loop, 'step_failure_budget')


def abandon(loop, reason):
    state = loop.memory.capital_investment
    loop.memory.failures[state['spec']['key']] = 2
    loop.memory.event('capital_abandoned', key=state['spec']['key'], reason=reason,
                      unit_number=state['unit_number'], tick=loop.memory.last_tick)
    loop._trace.emit('capital_abandoned', {'key': state['spec']['key'], 'reason': reason})
    # Paid entities stay in place and the ordinary planner can reuse them.
    loop.memory.capital_investment = None


def _unresolved_work(memory, snapshot=None, *, before_transfer_rpc=False):
    """Keep every durable action/receipt owner intact until reconciliation."""
    owners = ('background_job', 'background_attempt', 'background_step', 'transfer_recovery')
    if not before_transfer_rpc:
        owners += ('pending', 'attempt')
    if any(getattr(memory, name, None) is not None for name in owners):
        return True
    return bool(snapshot is not None and snapshot.factory.get('crafting_queue', 0))


def _protected_work(snapshot):
    for capability in ('input_routes', 'output_buffers', 'mining_outposts'):
        for row in snapshot.factory.get(capability, {}).get('sources', {}).values():
            if row.get('state') in {'building', 'fault'}:
                return True
    return False


def frontier(loop, snapshot):
    """Final capability-composed frontier: urgent work, committed kit, optional work."""
    original, blocker = loop._compile_candidates(snapshot)
    if blocker == SupplyAliasConflict.reason:
        return original, blocker
    if any('successor_project' in (p.materials or {}) for p in original):
        return original, blocker  # An explicit successor proposal is not another capital kit.
    if not enabled(loop) or loop.memory.active_goal != 'rocket_launch':
        return original, blocker
    state = loop.memory.capital_investment
    loop._capital_deadline_snapshot = snapshot
    if (loop._execution_barrier(snapshot)
            or not capital.frontier_active(loop.memory.status, loop._persistent_block_active(),
                getattr(loop, '_source_reevaluation_planning', False))):
        return original, blocker
    if (state and snapshot.tick >= state['deadline_tick']
            and not _unresolved_work(loop.memory, snapshot)):
        abandon(loop, 'bounded_investment_deadline')
        loop._capital_deadline_expired_tick = snapshot.tick
        state = None
    planner = None
    def current_planner():
        # Most frontiers return ready work without inspecting any investment.
        # Do not rebuild a supply ledger unless a distinct capital query needs it.
        nonlocal planner
        if planner is None:
            planner = getattr(loop, 'planner_type', ReadyWorkPlanner)(loop.catalog, snapshot, 'rocket_launch')
        return planner
    def admissible(plan):
        marker = (plan.materials or {}).get(capital.MARKER)
        return (not marker or (capital.matches(plan, state) if state is not None
                               else _available(loop, marker['spec'], snapshot)))
    def feasible(plan):
        return (admissible(plan) and len(plan.steps) == 1 and loop._step_allowed(plan.steps[0], snapshot)
                and not plan.steps[0].satisfied(snapshot)
                and loop.memory.failures.get(plan.id, 0) < 2
                and capital.costs_allowed(plan, snapshot, state, loop.catalog))
    def record_gather(plan):
        if plan.steps[0].action == 'factory_gather':
            snapshot._capital_frontier_gather = {
                'id': plan.id, 'investment': plan.materials[capital.MARKER]}

    safe = [plan for plan in original
            if admissible(plan)
            and capital.costs_allowed(plan, snapshot, state, loop.catalog)]
    # An in-flight craft retains output locks, and no capital construction joins it.
    if snapshot.factory.get('crafting_queue', 0) or getattr(loop.memory, 'background_job', None):
        safe = [p for p in safe if not (p.materials or {}).get(capital.MARKER)]
        return safe or [Plan('capital:crafting-wait', 'rocket_launch',
                            'Protect the committed kit while native crafting continues',
                            (Step('factory_wait', 'crafting_idle', timeout_ticks=1800),))], blocker
    rejected_capital = any((p.materials or {}).get(capital.MARKER)
                           and not admissible(p) for p in original)
    if original and (not safe or rejected_capital):
        # Recompile the ordinary primary after rejecting an investment, even
        # when an old lookahead alternative survived or another kit is active.
        # Existing held-kit cost checks still apply. Keep those alternatives;
        # they must not hide the current production need indefinitely.
        planner = current_planner()
        planner._economic_acquiring = True
        try:
            ordinary = list(planner.candidates())
            ordinary = [p for p in ordinary if feasible(p)]
            tracked = getattr(loop, '_tracked_plan', None)
            if tracked:
                ordinary = [tracked(p, snapshot) for p in ordinary]
            retained = {}
            for candidate in [*ordinary, *safe]:
                retained.setdefault(candidate.id, candidate)
            safe = list(retained.values())
            snapshot._capital_recompiled_gather_ids = [p.id for p in ordinary
                if p.steps[0].action == 'factory_gather']
        finally:
            planner._economic_acquiring = False
    # Preserve native binding and urgent power/burner maintenance.
    boiler = snapshot.factory.get('entities', {}).get('utility:boiler', {})
    if (snapshot.factory.get('player_bound') is not True or snapshot.factory.get('player_connected') is not True
            or boiler and boiler.get('fuel', {}).get('coal', 0) < 5):
        return safe, blocker
    evidence = candidate_evidence(snapshot, loop.catalog, safe)
    urgent = capital.urgent_frontier(safe, evidence)
    if urgent:
        return urgent, blocker
    if state:
        try:
            plan = capital.continuation(current_planner(), state['spec'])
            tracked = getattr(loop, '_tracked_plan', None)
            if tracked:
                plan = tracked(plan, snapshot)
            if feasible(plan):
                if plan.steps[0].action == 'factory_wait':
                    work = [p for p in safe if capital.MARKER not in (p.materials or {})
                            and all(s.action not in {'factory_wait', 'factory_place', 'factory_configure',
                                                     'factory_connect', 'factory_craft', 'factory_craft_job'}
                                    for s in p.steps)]
                    return work or [plan], ''
                record_gather(plan)
                return [plan], ''
        except (ValueError, KeyError):
            pass  # Never bypass capability guards with a less capable planner.
        return safe, blocker or 'No safe continuation for committed capital investment'
    if (getattr(loop.memory, 'solid_funding', None) is not None
            or getattr(loop.memory, 'coal_funding', None) is not None
            or _protected_work(snapshot) or not snapshot.factory.get('research')
            or any(p.steps[0].action not in {'factory_wait', 'factory_gather'}
                   and capital.MARKER not in (p.materials or {}) for p in safe)):
        return safe, blocker
    if getattr(loop, '_capital_deadline_expired_tick', None) == snapshot.tick:
        return safe, blocker
    for plan in capital.offers(current_planner()):
        if loop.memory.failures.get(plan.materials[capital.MARKER]['spec']['key'], 0) >= 2:
            continue
        tracked = getattr(loop, '_tracked_plan', None)
        if tracked:
            plan = tracked(plan, snapshot)
        if feasible(plan):
            # A single profitable investment is a committed strategic alternative,
            # not eight interchangeable acquisition tasks that can eat one another's kit.
            record_gather(plan)
            return [plan, *[p for p in safe if p.id != plan.id]][:8], blocker
    return safe, blocker
