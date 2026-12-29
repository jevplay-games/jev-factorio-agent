"""Persistent observation of useful progress. Never restart or actuate a game.

The probe is an operator-pinned, read-only adapter returning small JSON. An
optional display adapter receives only the classified status on stdin. Neither
adapter is a gameplay controller, model client or recovery authority.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import threading
import time


def number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def counter(value):
    return type(value) is int and value >= 0


def progress_tick(value):
    return counter(value) and value <= 2**53 - 1


def _valid_force_index(value):
    return type(value) is int and 1 <= value <= 2**31 - 1


def _valid_unit_number(value):
    return type(value) is int and 1 <= value <= 2**53 - 1


def background_sample(checkpoint):
    """Project the controller's receipt-bound craft observation for its probe.

    This reads retained native evidence; it cannot verify completion or dispatch
    anything. The trusted probe must read an atomic, identity-pinned checkpoint.
    """
    job = checkpoint.get('background_job')
    if job is None:
        return None
    attempt = checkpoint.get('background_attempt')
    step = checkpoint.get('background_step')
    if not all(isinstance(x, dict) for x in (job, attempt, step)):
        raise ValueError('unbound background craft')
    parameters = job.get('parameters')
    if (not isinstance(parameters, dict) or job.get('failed') != ''
            or job.get('session_id') != checkpoint.get('session_id')
            or attempt.get('action') != 'factory_craft_job'
            or attempt.get('plan_id') != job.get('plan_id')
            or attempt.get('receipt') != parameters.get('receipt')
            or attempt.get('step_index') != 0
            or attempt.get('step_sha256') != hashlib.sha256(json.dumps(
                step, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()
            or step.get('action') != 'factory_craft_job'
            or step.get('parameters') != parameters):
        raise ValueError('unbound background craft')
    return dict(receipt=parameters.get('receipt'), requested=parameters.get('batches'),
                finished=job.get('finished'), started_tick=job.get('started_tick'),
                last_progress_tick=job.get('last_progress_tick'),
                deadline_tick=job.get('deadline_tick'), observed_tick=checkpoint.get('last_tick'))


class _InvalidBaseline(ValueError):
    """Stored evidence is unusable even if the current probe is valid."""


def _valid_advancement(stamp, value, tick, reference):
    return stamp is None or (number(stamp) and number(reference)
                             and 0 <= stamp <= reference and value > 0 and tick > 0)


def craft_progress(sample, previous, now, *, prior_at=None):
    """Require observed counter movement, not a fresh timestamp or new job ID."""
    if sample is None:
        return None
    if not isinstance(sample, dict):
        raise ValueError('invalid tracked craft evidence')
    keys = ('requested', 'finished', 'started_tick', 'last_progress_tick',
            'deadline_tick')
    receipt = sample.get('receipt')
    if (not isinstance(receipt, str) or not 1 <= len(receipt) <= 128
            or not progress_tick(sample.get('observed_tick'))
            or any(not counter(sample.get(k)) for k in keys)
            or not 0 <= sample['finished'] < sample['requested'] <= 200
            or (sample['finished'] == 0
                and sample['last_progress_tick'] != sample['started_tick'])
            or not sample['started_tick'] <= sample['last_progress_tick']
            <= sample['observed_tick'] < sample['deadline_tick']):
        raise ValueError('invalid tracked craft evidence')
    result = {k: sample[k] for k in ('receipt', *keys, 'observed_tick')}
    result['advanced_at'] = None
    if isinstance(previous, dict) and previous.get('receipt') == receipt:
        fixed = ('requested', 'started_tick', 'deadline_tick')
        counters = ('finished', 'last_progress_tick', 'observed_tick')
        if (not progress_tick(previous.get('observed_tick'))
                or any(not counter(previous.get(k)) for k in keys)
                or (previous['finished'] == 0
                    and previous['last_progress_tick'] != previous['started_tick'])
                or any(previous[k] != sample[k] for k in fixed)
                or any(sample[k] < previous[k] for k in counters)
                or not previous['started_tick'] <= previous['last_progress_tick']
                <= previous['observed_tick']):
            raise ValueError('tracked craft evidence regressed or changed')
        count_moved = sample['finished'] > previous['finished']
        tick_moved = sample['last_progress_tick'] > previous['last_progress_tick']
        if count_moved != tick_moved:
            raise ValueError('tracked craft counter and event tick disagree')
        stamp = previous.get('advanced_at')
        if ('advanced_at' not in previous
                or not _valid_advancement(stamp, previous['finished'],
                                          previous['last_progress_tick'] - previous['started_tick'],
                                          now if prior_at is None else prior_at)):
            raise _InvalidBaseline('invalid tracked craft progress time')
        result['advanced_at'] = now if count_moved else stamp
    return result


def research_sample(observation, validation, *, session_id, execution_id, checkpoint_tick, now):
    """Project a recent accepted native observation from a trusted event reader.

    The caller pins the campaign, execution and read-only log source. Event
    pairing is required: a model request or an unvalidated snapshot is not an
    accepted native observation. This does not verify research completion.
    """
    try:
        observed, accepted = observation['payload'], validation['payload']
        snapshot = observed['snapshot']; factory = snapshot['factory']
        tick = snapshot['tick']; runtime = factory['acceptance_runtime']
        if (observation['event_type'] != 'observation'
                or validation['event_type'] != 'observation_validated'
                or observed['status'] != 'ok' or accepted['accepted'] is not True
                or not isinstance(observed['observation_id'], str)
                or not observed['observation_id']
                or observed['observation_id'] != accepted['observation_id']
                or snapshot['world_kind'] != 'fle'
                or type(tick) is not int or type(checkpoint_tick) is not int
                or not 0 <= tick <= checkpoint_tick
                or snapshot['session_id'] != session_id
                or factory['tick'] != tick or factory['observation_snapshot_schema'] != 2
                or runtime['schema'] != 1 or runtime['session_id'] != session_id
                or not _valid_force_index(runtime['force_index'])
                or runtime['speed'] != 1 or runtime['tick_paused'] is not False):
            raise ValueError('unbound research observation')
        for event, payload in ((observation, observed), (validation, accepted)):
            stamp = datetime.fromisoformat(event['time']['utc'].replace('Z', '+00:00'))
            if (stamp.tzinfo is None or not now - 30 <= stamp.timestamp() <= now + 2
                    or payload['session_id'] != session_id or payload['world_kind'] != 'fle'
                    or payload['factorio_tick'] != tick or event['time']['factorio_tick'] != tick
                    or payload['supervisor_provenance']['execution_id'] != execution_id):
                raise ValueError('stale or unbound research observation')
        technology = factory.get('research')
        if not technology:
            return None
        return {'technology': technology, 'force_index': runtime['force_index'],
                'progress': factory['research_progress'], 'observed_tick': tick}
    except (KeyError, TypeError, AttributeError, OverflowError) as error:
        raise ValueError('invalid research observation') from error


def research_progress(sample, previous, now, *, prior_at=None):
    """Count only advancing native research fraction and observation tick."""
    if sample is None:
        return None
    if (not isinstance(sample, dict)
            or not isinstance(sample.get('technology'), str)
            or not 1 <= len(sample['technology']) <= 128
            or not _valid_force_index(sample.get('force_index'))
            or not number(sample.get('progress')) or not 0 <= sample['progress'] < 1
            or not progress_tick(sample.get('observed_tick'))):
        raise ValueError('invalid tracked research evidence')
    result = {k: sample[k] for k in ('technology', 'force_index', 'progress', 'observed_tick')}
    result['advanced_at'] = None
    if (isinstance(previous, dict) and all(previous.get(k) == sample[k]
                                         for k in ('technology', 'force_index'))):
        old_progress, old_tick = previous.get('progress'), previous.get('observed_tick')
        if (not _valid_force_index(previous.get('force_index')) or not progress_tick(old_tick)
                or not number(old_progress) or not 0 <= old_progress < 1
                or sample['progress'] < old_progress or sample['observed_tick'] < old_tick
                or (sample['progress'] > old_progress and sample['observed_tick'] == old_tick)):
            raise ValueError('tracked research evidence regressed or changed')
        stamp = previous.get('advanced_at')
        if ('advanced_at' not in previous
                or not _valid_advancement(stamp, old_progress, old_tick,
                                          now if prior_at is None else prior_at)):
            raise _InvalidBaseline('invalid tracked research progress time')
        result['advanced_at'] = now if sample['progress'] > old_progress else stamp
    return result


def smelting_sample(observation, validation, **binding):
    """Project registered native furnaces from the same accepted event contract."""
    research_sample(observation, validation, **binding)  # Also validates idle research.
    factory = observation['payload']['snapshot']['factory']
    entities = factory.get('entities')
    if not isinstance(entities, dict):
        raise ValueError('missing native furnace observations')
    machines = []
    seen_units = set()
    for recipe in ('iron-plate', 'copper-plate', 'steel-plate'):
        role = 'recipe:' + recipe
        row = entities.get(role)
        if row is None:
            continue
        if (not isinstance(row, dict) or row.get('name') not in (
                'stone-furnace', 'steel-furnace', 'electric-furnace')):
            raise ValueError('invalid registered furnace')
        unit = row.get('unit_number')
        if not _valid_unit_number(unit):
            raise ValueError('invalid registered furnace unit number')
        if unit in seen_units:
            raise ValueError('duplicate registered furnace')
        seen_units.add(unit)
        # Empty furnaces have no active recipe. Neither idle inventory nor an
        # unrelated recipe supplies activity credit for this registered role.
        if row.get('recipe') != recipe:
            continue
        machines.append({key: row.get(key) for key in (
            'unit_number', 'name', 'recipe', 'products_finished', 'crafting')} | {'role': role})
    return {'observed_tick': factory['tick'],
            'force_index': factory['acceptance_runtime']['force_index'], 'machines': machines}


def smelting_progress(sample, previous, now, *, prior_at=None):
    """Require a stable furnace identity and increasing native completed batches."""
    if sample is None:
        return None
    if (not isinstance(sample, dict) or not progress_tick(sample.get('observed_tick'))
            or not _valid_force_index(sample.get('force_index'))
            or not isinstance(sample.get('machines'), list)
            or len(sample['machines']) > 3):
        raise ValueError('invalid native smelting evidence')
    old = previous if isinstance(previous, dict) else {}
    old_machines = old.get('machines', [])
    if not isinstance(old_machines, list) or len(old_machines) > 3:
        raise _InvalidBaseline('invalid retained native smelting evidence')
    if old and (not _valid_force_index(old.get('force_index'))
                or not progress_tick(old.get('observed_tick'))):
        raise _InvalidBaseline('invalid retained native smelting evidence')
    seen_old = set()
    for row in old_machines:
        if (not isinstance(row, dict) or not _valid_unit_number(row.get('unit_number'))
                or row.get('recipe') not in (
                    'iron-plate', 'copper-plate', 'steel-plate')
                or row.get('role') != 'recipe:' + row['recipe']
                or row.get('name') not in ('stone-furnace', 'steel-furnace', 'electric-furnace')
                or not progress_tick(row.get('products_finished'))
                or type(row.get('crafting')) is not bool
                or row['role'] in seen_old or row['unit_number'] in seen_old
                or 'advanced_at' not in row
                or not _valid_advancement(row.get('advanced_at'), row['products_finished'],
                                          old['observed_tick'], now if prior_at is None else prior_at)):
            raise _InvalidBaseline('invalid retained native smelting evidence')
        seen_old.update((row['role'], row['unit_number']))
    result = {'observed_tick': sample['observed_tick'],
              'force_index': sample['force_index'], 'machines': []}
    seen = set()
    for machine in sample['machines']:
        if (not isinstance(machine, dict) or not _valid_unit_number(machine.get('unit_number'))
                or machine.get('recipe') not in (
                    'iron-plate', 'copper-plate', 'steel-plate')
                or machine.get('role') != 'recipe:' + machine['recipe']
                or machine.get('name') not in ('stone-furnace', 'steel-furnace', 'electric-furnace')
                or not progress_tick(machine.get('products_finished'))
                or type(machine.get('crafting')) is not bool
                or machine['role'] in seen or machine['unit_number'] in seen):
            raise ValueError('invalid native furnace counter')
        seen.update((machine['role'], machine['unit_number']))
        identity = ('unit_number', 'role', 'name', 'recipe')
        prior = next((row for row in old_machines if isinstance(row, dict)
                      and all(row.get(k) == machine[k] for k in identity)), None)
        row = {key: machine[key] for key in (*identity, 'products_finished', 'crafting')}
        row['advanced_at'] = None
        if prior is not None and old.get('force_index') == sample['force_index']:
            count, tick = prior.get('products_finished'), old.get('observed_tick')
            if (machine['products_finished'] < count or sample['observed_tick'] < tick
                    or machine['products_finished'] > count and sample['observed_tick'] == tick):
                raise ValueError('native furnace counter regressed or changed')
            stamp = prior.get('advanced_at')
            row['advanced_at'] = now if machine['products_finished'] > count else stamp
        result['machines'].append(row)
    return result


def completed_progress_sample(checkpoint, owner, *, owner_qualified=False):
    """Project completed work without treating bounded history eviction as loss.

    The adapter must independently bind a qualified owner to the exact reviewed
    script, execution, live child and checkpoint session. Its retained watermark
    supplements history; it never supplies a new completion time.
    """
    session = checkpoint.get('session_id')
    tick = checkpoint.get('last_tick')
    history = checkpoint.get('history')
    if (not isinstance(session, str) or not session
            or type(tick) is not int or tick < 0
            or not isinstance(history, list) or len(history) > 65):
        raise ValueError('invalid completed progress checkpoint')
    useful = []
    for row in history:
        if not isinstance(row, dict):
            raise ValueError('invalid completed progress history')
        if (row.get('kind') == 'background_job_completed'
                or row.get('kind') == 'step_verified' and row.get('action') not in
                (None, 'factory_wait', 'idle', 'observe', 'verify')):
            value = row.get('tick')
            if type(value) is not int or not 0 <= value <= tick:
                raise ValueError('invalid completed progress tick')
            useful.append(value)
    if owner_qualified:
        watermark = owner.get('useful_tick')
        if (owner.get('session_id') != session or type(watermark) is not int
                or not 0 <= watermark <= tick):
            raise ValueError('invalid qualified owner progress watermark')
        useful.append(watermark)
    return {'progress_tick': max(useful, default=0),
            'last_progress_at': owner.get('last_useful_action_at')}


def classify(sample, previous, now, session_id, *, heartbeat_seconds=30,
             stall_seconds=120):
    """Do not turn process liveness, tick movement or a restart into progress."""
    previous = previous if isinstance(previous, dict) else {}
    prior = previous if previous.get('session_id') == session_id else {}
    prior_at = prior.get('at')
    valid_prior_at = number(prior_at) and prior_at >= 0
    clock_regressed = valid_prior_at and now + 2 < prior_at
    prior_tick, prior_stamp = prior.get('progress_tick'), prior.get('last_progress_at')
    # A poll before any verified work writes two explicit nulls.
    empty_watermark = ('progress_tick' in prior and 'last_progress_at' in prior
                       and prior_tick is None and prior_stamp is None)
    prior_tick = prior_tick if progress_tick(prior_tick) else None
    clock_reason = 'monitor clock regressed'
    # A rollback can leave retained evidence ahead of the current poll. Keep
    # the earlier poll as its bound while the clock catches up.
    rollback = prior.get('rollback_at')
    valid_rollback = number(rollback) and rollback >= 0
    reference_at = prior_at if valid_prior_at else None
    if valid_rollback and (reference_at is None or rollback > reference_at):
        reference_at = rollback
    valid_prior_stamp = (prior_tick is not None and reference_at is not None and number(prior_stamp)
                         and 0 <= prior_stamp <= reference_at + 2)
    # Explicit null allows a first timestamp. A missing field may have lost one.
    invalid_stamp = ('last_progress_at' not in prior or
                     (prior_stamp is not None and not valid_prior_stamp))
    rejected = prior.get('rejected_progress_time', False)
    rejected_stamp = (prior_tick is not None and
                      (invalid_stamp or rejected is not False))
    valid_prior_stamp = valid_prior_stamp and not rejected_stamp
    future_prior_stamp = valid_prior_stamp and prior_stamp > now + 2
    result = {'schema': 1, 'at': now, 'session_id': session_id,
              'status': 'unknown', 'attention': True,
              'reason': clock_reason if future_prior_stamp else 'probe unavailable',
              'last_progress_at': prior_stamp if valid_prior_stamp else None,
              'progress_tick': prior_tick,
              'progress_age_seconds': None, 'blocked_since': None,
              'blocked_age_seconds': None, 'pending': False,
              'automatic_recovery_allowed': False, 'craft_progress': None,
              'research_progress': None, 'smelting_progress': None}
    prior_status = prior.get('status')
    displayed_since = prior.get('blocked_since')
    displayed_wait = prior_status in ('blocked', 'uncertain', 'crafting', 'researching', 'smelting')
    non_wait_status = prior_status in ('unknown', 'progressing', 'no_progress', 'stopped', 'completed')
    invalid_native_baseline = 'invalid retained native progress evidence'
    # Early returns may save a rejection without a probe error. A running poll
    # that repairs a stored native baseline also displays unknown, but accepts
    # the current observation and can end a wait.
    prior_rejected = (prior.get('probe_error') or prior.get('clock_warning')
                      or (prior_status == 'unknown'
                          and prior.get('reason') != invalid_native_baseline))
    if displayed_wait:
        valid_display = (valid_prior_at and number(displayed_since)
                         and 0 <= displayed_since <= reference_at)
    else:
        valid_display = displayed_since is None and ('status' not in prior or non_wait_status)
    has_episode = 'accepted_blocked_since' in prior
    if has_episode or valid_rollback:
        since = prior.get('accepted_blocked_since')
        valid_episode = has_episode and (since is None or (
            number(since) and reference_at is not None and 0 <= since <= reference_at))
        # A rejected poll can display a wait without accepting its start.
        if (displayed_wait and valid_display and not prior_rejected
                and (not valid_episode or since != displayed_since)):
            since = displayed_since
            valid_episode = False
        elif not valid_episode or (since is not None and non_wait_status and not prior_rejected):
            since = None
            valid_episode = False
    else:
        # Older states stored the episode only in the displayed classification.
        since = displayed_since
        valid_episode = valid_display and (since is None or (
            not prior_rejected and (since <= now or clock_regressed)))
        if not valid_episode:
            since = None
    result['accepted_blocked_since'] = since
    if prior and (not valid_prior_at or invalid_stamp or not valid_display or not valid_episode
                  or ('rollback_at' in prior and not valid_rollback)
                  or (prior_tick is None and not empty_watermark)
                  or type(rejected) is not bool):
        result['state_error'] = 'Jev warning: invalid stored state'
    if future_prior_stamp or (reference_at is not None and now < reference_at):
        result['rollback_at'] = reference_at
    if rejected_stamp:
        result['rejected_progress_time'] = True
    native_fields = (('background_craft', 'craft_progress', craft_progress),
                     ('native_research', 'research_progress', research_progress),
                     ('native_smelting', 'smelting_progress', smelting_progress))
    # A rejected poll must carry the original time with its retained evidence.
    # Accepted observations can use the monitor poll time itself.
    missing_retained_time = prior_rejected and 'native_observed_at' not in prior
    native_at = prior.get('native_observed_at', None if missing_retained_time else prior_at)
    valid_native_at = (number(native_at) and reference_at is not None
                       and 0 <= native_at <= reference_at)
    if 'native_observed_at' in prior and not valid_native_at:
        result['state_error'] = 'Jev warning: invalid stored state'
    invalid_baselines = set()
    for _, key, project in native_fields:
        retained = prior.get(key)
        if retained is None:
            continue
        if missing_retained_time:
            result['state_error'] = 'Jev warning: invalid stored state'
            continue
        try:
            baseline = project(retained, retained, native_at)
        except ValueError:
            invalid_baselines.add(key)
            result['state_error'] = 'Jev warning: invalid stored state'
            continue
        if valid_native_at:
            result[key] = baseline
            result['native_observed_at'] = native_at
    if clock_regressed:
        result['reason'] = clock_reason
        return result
    if not isinstance(sample, dict) or sample.get('session_id') != session_id:
        return result
    at = sample.get('at')
    if not number(at) or not 0 <= at <= now + 2 or now - at > heartbeat_seconds:
        result['reason'] = 'stale or invalid controller heartbeat'
        return result
    status, phase = sample.get('checkpoint_status'), sample.get('owner_phase')
    status = status if isinstance(status, str) else None
    terminal = {}
    if phase == 'stopped_by_service_owner':
        terminal = {'status': 'stopped', 'reason': 'stopped by service owner'}
    elif status == 'completed':
        terminal = {'status': 'completed', 'reason': 'campaign completed'}

    tick, stamp = sample.get('progress_tick'), sample.get('last_progress_at')
    progress_error = None
    if (not progress_tick(tick) or 'last_progress_at' not in sample
            or (stamp is not None and (not number(stamp) or not 0 <= stamp <= now + 2))):
        progress_error = 'invalid progress evidence'
    elif prior_tick is not None and tick < prior_tick:
        progress_error = 'verified progress tick regressed'
    repeated_tick = prior_tick == tick and (prior_stamp is not None or rejected_stamp)
    if progress_error or (repeated_tick and future_prior_stamp):
        result['reason'] = progress_error or clock_reason
        if terminal:
            result.update(terminal)
            if progress_error:
                result['probe_error'] = 'invalid probe fields'
            if future_prior_stamp:
                result['clock_warning'] = clock_reason
        return result
    # A repeated historical tick cannot be made fresh by a rewritten timestamp.
    if repeated_tick:
        stamp = prior_stamp if valid_prior_stamp else None
    result['pending'] = sample.get('pending') is True
    # After a long observer gap, a larger counter only proves work occurred
    # sometime during that gap. Establish a fresh baseline before crediting it.
    continuous_sample = valid_native_at and 0 <= now - native_at < stall_seconds
    valid_pending = 'pending' not in sample or type(sample['pending']) is bool
    errors = [] if valid_pending else ['invalid pending flag']
    baseline_error = None
    current_native = {}
    for field, key, project in native_fields:
        current = sample.get(field)
        try:
            if key in invalid_baselines:
                raise _InvalidBaseline(invalid_native_baseline)
            current_native[key] = project(current, result[key] if continuous_sample else None,
                                          now, prior_at=native_at)
        except _InvalidBaseline as error:
            result['state_error'] = 'Jev warning: invalid stored state'
            baseline_error = str(error)
            try:
                current_native[key] = project(current, None, now)
            except ValueError as probe_error:
                errors.append(str(probe_error))
        except ValueError as error:
            errors.append(str(error))
    craft_stamp = (current_native.get('craft_progress') or {}).get('advanced_at')
    research_stamp = (current_native.get('research_progress') or {}).get('advanced_at')
    smelting = current_native.get('smelting_progress')
    advancing_furnaces = [row for row in (smelting or {}).get('machines', [])
        if row['crafting'] and number(row['advanced_at'])
        and now - row['advanced_at'] < stall_seconds]
    reason = sample.get('reason')
    valid_phase = 'owner_phase' not in sample or isinstance(phase, str)
    valid_reason = reason is None or isinstance(reason, str)
    if terminal:
        result.update(terminal, attention=False)
    elif sample.get('owner_alive') is not True or sample.get('child_alive') is not True:
        result.update(status='stopped', reason='controller process unavailable')
    elif status in ('blocked', 'uncertain'):
        blocked_since = now if since is None else since
        result.update(status=status, reason=(reason or status)[:180] if valid_reason
                      else 'invalid controller reason',
                      blocked_since=blocked_since, blocked_age_seconds=max(0, now - blocked_since))
        # A policy wait affects the next foreground choice. It does not stop an
        # already admitted native craft whose receipt-bound counter is moving.
        # Native uncertainty and unrelated holds keep their attention priority.
        policy_wait = (valid_phase and not errors and not baseline_error
                       and status == 'blocked'
                       and isinstance(reason, str) and reason in (
                           'low choice confidence', 'Candidate evidence insufficient'))
        if (policy_wait
                and number(craft_stamp) and now - craft_stamp < stall_seconds):
            result.update(status='crafting', reason='tracked craft is advancing; foreground decision waiting',
                          attention=False, foreground_status=status,
                          foreground_reason=reason)
        elif (policy_wait
                and number(research_stamp)
                and now - research_stamp < stall_seconds):
            result.update(status='researching', reason='native research is advancing; foreground decision waiting',
                          attention=False, foreground_status=status,
                          foreground_reason=reason)
        elif policy_wait and advancing_furnaces:
            result.update(status='smelting',
                          reason='native furnace production is advancing; foreground decision waiting',
                          attention=False, foreground_status=status, foreground_reason=reason)
    elif status != 'running':
        result['reason'] = 'unrecognized controller state'
    elif not valid_phase:
        result['reason'] = 'invalid owner phase'
    elif not valid_reason:
        result['reason'] = 'invalid controller reason'
    elif errors:
        result['reason'] = errors[0]
    elif baseline_error:
        result['reason'] = baseline_error
    elif number(craft_stamp) and now - craft_stamp < stall_seconds:
        result.update(status='progressing', reason='tracked craft is advancing', attention=False)
    elif number(research_stamp) and now - research_stamp < stall_seconds:
        result.update(status='progressing', reason='native research is advancing', attention=False)
    elif advancing_furnaces:
        result.update(status='progressing', reason='native furnace production is advancing', attention=False)
    elif stamp is None or now - stamp >= stall_seconds:
        result.update(status='no_progress', reason=('awaiting verified progress' if stamp is None
                      else 'no recent verified useful action'))
    else:
        result.update(status='progressing', reason='verified useful progress', attention=False)
    # Newly learned receipts may be historical, so retain their supplied
    # completion time. An invalid probe cannot replace the last usable watermarks.
    valid_controller = (
        valid_phase and valid_pending and valid_reason
        and status in ('running', 'blocked', 'uncertain', 'completed')
        and all(type(sample.get(key)) is bool for key in ('owner_alive', 'child_alive')))
    valid_probe = valid_controller and not errors
    if valid_probe:
        # A continuing wait can still need the earlier clock bound.
        if since is None or result['blocked_since'] is None:
            result.pop('rollback_at', None)
        result.pop('native_observed_at', None)
        if prior_tick is None or tick > prior_tick:
            result.pop('rejected_progress_time', None)
        result.update(progress_tick=tick, last_progress_at=stamp,
                      progress_age_seconds=max(0, now - stamp) if stamp is not None else None)
        result['accepted_blocked_since'] = result['blocked_since']
        result.update(current_native)
    else:
        result['probe_error'] = 'invalid probe fields'
        result['attention'] = True
    return result


def banner(state):
    status = state['status']
    if status == 'progressing':
        return ''
    if status == 'crafting':
        craft = state['craft_progress']
        return (f"Jev crafting: {craft['finished']}/{craft['requested']} batches"
                f" | Foreground waiting: {state['foreground_reason']}")[:240]
    if status == 'researching':
        research = state['research_progress']
        return (f"Jev researching: {research['technology']} {research['progress']:.1%}"
                f" | Foreground waiting: {state['foreground_reason']}")[:240]
    if status == 'smelting':
        return ("Jev smelting: native furnace production advancing"
                f" | Foreground waiting: {state['foreground_reason']}")[:240]
    age = state.get('progress_age_seconds')
    suffix = f' | {int(age // 60)}m since progress' if number(age) else ''
    warning = state.get('clock_warning')
    warning_suffix = f' | Jev warning: {warning}' if warning else ''
    return ('Jev ' + status.replace('_', ' ') + ': ' + state['reason'] + suffix + warning_suffix)[:240]


def monitor_json(raw):
    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('duplicate key in monitor JSON')
            value[key] = item
        return value

    def reject_nonfinite(_):
        raise ValueError('nonfinite number in monitor JSON')

    def finite_float(text):
        value = float(text)
        if not math.isfinite(value):
            reject_nonfinite(text)
        return value

    try:
        value = json.loads(raw, object_pairs_hook=unique_object,
                           parse_constant=reject_nonfinite, parse_float=finite_float)
    except RecursionError:
        raise ValueError('monitor JSON nesting exceeds bound') from None
    # Some JSON decoders accept nesting beyond Python's recursion limit.
    pending = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if not isinstance(item, (dict, list)):
            continue
        if depth > 64:
            raise ValueError('monitor JSON nesting exceeds bound')
        children = item.values() if isinstance(item, dict) else item
        pending.extend((child, depth + 1) for child in children)
    return value


def read_json(path, limit=65536):
    with Path(path).open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('monitor input exceeds bound')
    return monitor_json(raw)


def command(path):
    value = read_json(path)
    if (not isinstance(value, list) or not value or len(value) > 32
            or any(not isinstance(s, str) or not s or '\0' in s for s in value)
            or not Path(value[0]).is_absolute()):
        raise ValueError('adapter requires an absolute executable and argument list')
    return value


def atomic_json(path, data):
    path = Path(path)
    temp = path.with_name(path.name + '.tmp')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as stream:
        json.dump(data, stream, sort_keys=True, allow_nan=False)
        stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
    os.replace(temp, path)
    # Windows supports the flushed file plus same-directory atomic replacement,
    # but Python does not expose a portable parent-directory fsync there.
    # Keep the directory durability barrier mandatory on POSIX and let any real
    # open/fsync/close error propagate to the caller.
    if os.name == 'nt':
        return
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(directory)
    finally: os.close(directory)


def append_event(path, data, max_bytes=1024 * 1024, backups=3):
    path = Path(path)
    if path.exists() and path.stat().st_size >= max_bytes:
        for index in range(backups, 0, -1):
            source = path if index == 1 else path.with_name(path.name + f'.{index-1}')
            if source.exists():
                os.replace(source, path.with_name(path.name + f'.{index}'))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write(json.dumps(data, sort_keys=True, allow_nan=False) + '\n')
        stream.flush(); os.fsync(stream.fileno())


def probe_output(probe, timeout):
    """Read at most one byte past the limit, including on Windows pipes."""
    limit = 65536
    deadline = None if timeout is None else time.monotonic() + timeout
    process = subprocess.Popen(probe, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    results = queue.SimpleQueue()

    def remaining_time():
        return None if deadline is None else max(0, deadline - time.monotonic())

    def read_output():
        try:
            with process.stdout as stream:
                data = bytearray()
                while len(data) <= limit:
                    chunk = os.read(stream.fileno(), min(8192, limit + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                results.put(bytes(data))
        except BaseException as exc:
            results.put(exc)

    reader = threading.Thread(target=read_output, daemon=True)
    try:
        try:
            reader.start()
        except BaseException:
            process.stdout.close()
            raise
        try:
            output = results.get(timeout=remaining_time())
        except queue.Empty:
            raise subprocess.TimeoutExpired(probe, timeout) from None
        if isinstance(output, BaseException):
            raise output
        if len(output) > limit:
            raise ValueError('probe output exceeds bound')
        process.wait(timeout=remaining_time())
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, probe)
        return output
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def run_once(probe, display, state_dir, session_id, *, timeout=10,
             heartbeat_seconds=30, stall_seconds=120):
    root = Path(state_dir)
    state_error = None
    try:
        previous = read_json(root / 'status.json')
        if not isinstance(previous, dict):
            raise ValueError('stored state requires a JSON object')
        stored_session = previous.get('session_id')
        if not isinstance(stored_session, str) or not stored_session.strip():
            raise ValueError('stored state requires a session ID')
    except FileNotFoundError:
        previous = {}
    except (OSError, ValueError):
        previous = {}
        state_error = 'Jev warning: could not load stored state'
    error = None
    try:
        sample = monitor_json(probe_output(probe, timeout))
        if not isinstance(sample, dict):
            raise ValueError('probe requires a JSON object')
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sample = None; error = type(exc).__name__
    now = time.time()
    state = classify(sample, previous, now, session_id,
                     heartbeat_seconds=heartbeat_seconds, stall_seconds=stall_seconds)
    state['probe_error'] = error or state.get('probe_error')
    state_error = state_error or state.get('state_error')
    state['state_error'] = state_error
    state['banner'] = banner(state)
    if state['probe_error'] == 'invalid probe fields':
        state['banner'] = ' | '.join(filter(None, ('Jev warning: invalid probe fields',
                                                  state['banner'])))[:240]
    if state_error:
        state['attention'] = True
        state['banner'] = ' | '.join(filter(None, (state_error, state['banner'])))[:240]
    state['display_error'] = None
    if display:
        try:
            subprocess.run(display, input=json.dumps(state).encode(),
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=timeout, check=True)
        except (OSError, subprocess.SubprocessError) as exc:
            state['display_error'] = type(exc).__name__
    keys = ('status', 'reason', 'attention', 'state_error', 'probe_error',
            'display_error', 'clock_warning')
    if any(state.get(k) != previous.get(k) for k in keys):
        append_event(root / 'transitions.jsonl', state)
        print(json.dumps(state, sort_keys=True), flush=True)
    atomic_json(root / 'status.json', state)
    return state


def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe-command-file', required=True)
    parser.add_argument('--display-command-file')
    parser.add_argument('--state-dir', required=True)
    parser.add_argument('--session-id', required=True)
    parser.add_argument('--interval', type=float, default=15)
    parser.add_argument('--timeout', type=float, default=10)
    parser.add_argument('--heartbeat-seconds', type=float, default=30)
    parser.add_argument('--stall-seconds', type=float, default=120)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    if any(not number(v) or v <= 0 for v in (
            args.interval, args.timeout, args.heartbeat_seconds, args.stall_seconds)):
        parser.error('monitor intervals must be finite and positive')
    root = Path(args.state_dir); root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = (root / 'monitor.lock').open('a+')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    probe = command(args.probe_command_file)
    display = command(args.display_command_file) if args.display_command_file else None
    while True:
        started = time.monotonic()
        run_once(probe, display, root, args.session_id, timeout=args.timeout,
                 heartbeat_seconds=args.heartbeat_seconds, stall_seconds=args.stall_seconds)
        if args.once: return
        time.sleep(max(0, args.interval - (time.monotonic() - started)))


if __name__ == '__main__':
    main()
