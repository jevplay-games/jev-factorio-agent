"""Reconcile one proven pre-selection planner exit, without granting a retry.

This offline operation returns a proposed checkpoint; it never installs it,
starts a controller, queries a provider or attaches a game backend. The signed
owner must retain the original capture and install the reviewed proposal under
its writer lock, then use normal changed-contract source admission.
"""
from collections import deque
from contextlib import contextmanager
from copy import copy, deepcopy
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .provenance import digest_json

REASON = "Native buffer component dependency cycle"
EVENT = "native_planner_failure_reconciled"
_MAX_RESEARCH_EVENTS = 100000
_RESEARCH_FILES = ('manifest.json', 'integrity.json', 'events.jsonl')
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_CYCLE = ("ValueError: Native production cycle: technology:rocket-silo -> "
          "technology:concrete -> item:automation-science-pack -> "
          "item:iron-gear-wheel -> item:burner-inserter -> item:iron-gear-wheel")
_QUIESCENT = ("active_plan", "pending", "attempt", "native_pending", "native_attempt",
              "background_job", "background_attempt", "background_step", "transfer_recovery",
              "async_decision", "two_stage_decision", "capital_investment",
              "solid_funding", "coal_funding")


def _read(path, expected, limit):
    path = Path(path)
    if (type(expected) is not str or not _HASH.fullmatch(expected)
            or path.is_symlink() or not path.is_file()):
        raise ValueError("Planner fault evidence requires pinned regular files")
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("Planner fault evidence differs from its pinned capture")
    return data


def validate_record(memory, *, boundary=True):
    """Require the specific retained fault proof for this source-admission reason."""
    row = memory.planner_fault_recovery
    if not isinstance(row, dict):
        raise ValueError("Planner fault boundary lacks its unique reconciliation record")
    expected = {'kind', 'schema', 'reason', 'execution_id', 'owner_run_id', 'source_revision',
                'owner_sha256', 'checkpoint_sha256', 'terminal_sha256', 'console_sha256',
                'final_event_hash', 'prior_state_sha256', 'failures_sha256', 'tick'}
    if (set(row) != expected or type(row['schema']) is not int or row['schema'] != 1 or row['reason'] != REASON
            or row['kind'] != EVENT
            or (boundary and (memory.blocked_recovery is None
                or row['source_revision'] != memory.blocked_recovery['source_revision']
                or row['failures_sha256'] != digest_json(memory.failures)))
            or type(row['tick']) is not int or row['tick'] < 0
            or type(memory.last_tick) is not int or row['tick'] > memory.last_tick
            or type(row['execution_id']) is not str or not re.fullmatch(r'[0-9a-f]{32}', row['execution_id'])
            or type(row['owner_run_id']) is not str or not row['owner_run_id']
            or any(type(row[key]) is not str or not _HASH.fullmatch(row[key]) for key in (
                'owner_sha256', 'checkpoint_sha256', 'terminal_sha256', 'console_sha256',
                'prior_state_sha256', 'failures_sha256'))
            or type(row['final_event_hash']) is not str
            or not re.fullmatch(r'sha256:[0-9a-f]{64}', row['final_event_hash'])):
        raise ValueError("Invalid retained native planner fault proof")
    from .blocked_persistence import _source
    _source(row['source_revision'])


def _matches_envelope(event):
    payload = event['payload']
    tick = event['time']['factorio_tick']
    return ((event['session_id'] is None or event['session_id'] == payload.get('session_id'))
            and (tick is None or (type(payload.get('factorio_tick')) is int
                                  and tick == payload['factorio_tick']))
            and all(payload.get(key) == value for key, value in event['correlation'].items()))


def _open_nonblocking(path, flags):
    return os.open(path, flags | os.O_NONBLOCK)


@contextmanager
def _open_research(path):
    # Open nonblocking so a substituted named pipe can be rejected.
    try:
        stream = open(path, 'rb', opener=_open_nonblocking)
    except FileNotFoundError as error:
        if path.name == 'integrity.json':
            raise ValueError("Run is incomplete or unsealed") from error
        raise
    with stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Planner fault research evidence requires regular files")
        yield stream


def _event_lines(stream, limit):
    for count, line in enumerate(iter(lambda: stream.readline(limit + 1), b''), start=1):
        if count > _MAX_RESEARCH_EVENTS:
            raise ValueError("Evidence event count exceeds verification budget")
        if len(line) > limit:
            raise ValueError("Evidence event exceeds V1 size limit")
        if not line.endswith(b'\n'):
            raise ValueError("Incomplete evidence event")
        yield line


def _capture_research(source, capture, limit):
    for name in _RESEARCH_FILES:
        with _open_research(source / name) as stream:
            if name == 'events.jsonl':
                with (capture / name).open('wb') as target:
                    for line in _event_lines(stream, limit):
                        target.write(line)
            else:
                document = stream.read(limit + 1)
                if len(document) > limit:
                    raise ValueError("Evidence document exceeds V1 size limit")
                (capture / name).write_bytes(document)


def _recheck_research(source, capture, limit):
    # The private copy already passed verification. Compare every byte and EOF
    # against it, with bounded reads even when a source file has grown.
    for name in _RESEARCH_FILES:
        with _open_research(source / name) as current, (capture / name).open('rb') as pinned:
            for block in iter(lambda: pinned.read(limit), b''):
                if current.read(len(block)) != block:
                    raise ValueError("Planner fault research evidence changed during preparation")
            if current.read(1):
                raise ValueError("Planner fault research evidence changed during preparation")


def _validate_step_events(path, limit, start_sequence, capture_sequence, failure):
    trace = failure['trace_id']
    decision = failure['decision_id']
    observation_id = failure['observation_id']
    provenance = failure['supervisor_provenance']
    with path.open('rb') as stream:
        for line in _event_lines(stream, limit):
            event = json.loads(line)
            sequence, payload = event['sequence'], event['payload']
            if event['event_type'] == 'run_finished':
                break
            if sequence < start_sequence:
                # A new start cannot erase identities used earlier in the run.
                if (payload.get('trace_id') == trace
                        and decision in (payload.get('decision_id'), event['correlation'].get('decision_id'))):
                    raise ValueError("Planner fault lineage or nonmutation evidence disagrees")
            elif (not _matches_envelope(event)
                  or payload.get('trace_id') != trace
                  or payload.get('decision_id') != decision
                  or payload.get('supervisor_provenance') != provenance
                  or payload.get('action_id') is not None
                  or payload.get('model_call_id') is not None):
                raise ValueError("Planner fault lineage or nonmutation evidence disagrees")
            if (sequence < capture_sequence and event['event_type'] == 'observation'
                    and payload.get('trace_id') == trace and payload.get('status') == 'ok'
                    and payload.get('observation_id') == observation_id):
                raise ValueError("Planner fault lineage or nonmutation evidence disagrees")


def _final_failure(path, limit, source_revision, execution_id, owner_run_id):
    # Retain only the lineage anchors and terminal records of the latest step.
    allowed = {'step_started', 'controller_state', 'observation', 'observation_validated',
               'checkpoint_written', 'goal_checked', 'candidate_set_created', 'step_failed', 'run_finished'}
    start_event = observation_event = validation_event = None
    terminal = deque(maxlen=3)
    invalid_type = False
    with path.open('rb') as stream:
        for line in _event_lines(stream, limit):
            event = json.loads(line)
            kind = event['event_type']
            if kind == 'step_started':
                start_event = event
                observation_event = validation_event = None
                terminal.clear()
                invalid_type = False
            if start_event is None:
                continue
            if kind not in allowed:
                invalid_type = True
            if kind == 'observation':
                observation_event = event
            elif kind == 'observation_validated':
                validation_event = event
            terminal.append(event)
    if (start_event is None or invalid_type
            or [event['event_type'] for event in terminal] != [
                'candidate_set_created', 'step_failed', 'run_finished']
            or terminal[-1]['payload'] != {'outcome': 'error', 'error_type': 'ValueError'}):
        raise ValueError("Final planner decision is not a proven pre-selection failure")
    start = start_event['payload']
    failure = terminal[0]['payload']
    step_failure = terminal[1]['payload']
    provenance = failure.get('supervisor_provenance')
    if (observation_event is None or validation_event is None
            or observation_event['sequence'] >= validation_event['sequence']):
        raise ValueError("Planner fault lacks a final validated observation")
    observation = observation_event['payload']
    validation = validation_event['payload']
    snapshot = observation.get('snapshot')
    tick = failure.get('factorio_tick')
    session = failure.get('session_id')
    observation_id = failure.get('observation_id')
    if (type(failure.get('trace_id')) is not str or not failure['trace_id']
            or type(failure.get('decision_id')) is not str or not failure['decision_id']
            or type(observation_id) is not str or not observation_id
            or type(session) is not str or not session
            or type(tick) is not int or tick < 0
            or not isinstance(snapshot, dict) or snapshot.get('session_id') != session
            or type(snapshot.get('tick')) is not int or snapshot['tick'] != tick
            or not isinstance(provenance, dict)
            or provenance.get('code_revision') != source_revision
            or provenance.get('execution_id') != execution_id or provenance.get('run_id') != owner_run_id
            or start.get('session_id') not in (None, session)
            or (start.get('factorio_tick') is not None
                and (type(start['factorio_tick']) is not int or start['factorio_tick'] != tick))
            or any(row.get('observation_id') != observation_id
                   or row.get('session_id') != session
                   or type(row.get('factorio_tick')) is not int or row['factorio_tick'] != tick
                   for row in (observation, validation, failure, step_failure))
            or observation.get('status') != 'ok' or validation.get('accepted') is not True
            or any(row.get('status') != 'error' or not isinstance(row.get('error'), dict)
                   or row['error'].get('category') != 'invalid_data'
                   for row in (failure, step_failure))):
        raise ValueError("Planner fault lineage or nonmutation evidence disagrees")
    _validate_step_events(path, limit, start_event['sequence'], observation_event['sequence'], failure)
    return failure


def prepare(checkpoint, research_dir, terminal_path, console_path, *, pins, source_revision,
            owner_sha256, execution_id, owner_run_id, owner_pid, child_pid, lock_fd, lock_path):
    """Propose only the stopped-status reconciliation of an exact sealed fault.

    pins contains checkpoint/terminal/console SHA256 values and the trusted
    sealed final_event_hash. The caller supplies them from reviewed owner
    evidence. Process absence is an additional refusal check, never the proof
    of nonmutation: the sealed final decision must contain no request/dispatch.
    """
    from .compatible_recovery import require_writer_lock
    from .memory import load_checkpoint_bytes
    from .research_log import MAX_RECORD_BYTES, verify_run
    from .blocked_persistence import _source

    require_writer_lock(lock_fd, lock_path)
    _source(source_revision)
    pins = dict(pins)
    if (set(pins) != {'checkpoint_sha256', 'terminal_sha256', 'console_sha256', 'final_event_hash'}
            or type(owner_sha256) is not str or not _HASH.fullmatch(owner_sha256)
            or type(execution_id) is not str or not re.fullmatch(r'[0-9a-f]{32}', execution_id)
            or type(owner_run_id) is not str or not owner_run_id
            or any(type(pid) is not int or pid <= 1 or Path('/proc', str(pid)).exists()
                   for pid in (owner_pid, child_pid))):
        raise ValueError("Planner reconciliation requires stopped, pinned owner and child")
    raw = _read(checkpoint, pins['checkpoint_sha256'], 16 * 1024 * 1024)
    terminal = json.loads(_read(terminal_path, pins['terminal_sha256'], 64000))
    console = _read(console_path, pins['console_sha256'], 2 * 1024 * 1024).decode('utf-8')
    if (type(terminal.get('exit_code')) is not int or terminal['exit_code'] != 1
            or terminal.get('script_sha256') != owner_sha256
            or terminal.get('checkpoint_sha256') != pins['checkpoint_sha256']
            or console.rstrip().splitlines()[-1:] != [_CYCLE]):
        raise ValueError("Terminal evidence is not the reviewed native buffer planner fault")
    source = Path(research_dir)
    memory = None
    try:
        with tempfile.TemporaryDirectory(prefix='jev-planner-fault-') as temporary:
            capture = Path(temporary)
            _capture_research(source, capture, MAX_RECORD_BYTES)
            audit = verify_run(capture, expected_final_hash=pins['final_event_hash'],
                               max_events=_MAX_RESEARCH_EVENTS)
            if not audit['complete'] or audit['outcome'] != 'error':
                raise ValueError("Planner fault requires a sealed failed research run")
            failure = _final_failure(capture / 'events.jsonl', MAX_RECORD_BYTES,
                                     source_revision, execution_id, owner_run_id)
            data = json.loads(raw)
            memory = load_checkpoint_bytes(raw, data['session_id'], data['target'], checkpoint_path=Path(checkpoint))
            if (memory.status != 'running' or memory.reason or memory.step_index != 0
                    or memory.reservations or any(getattr(memory, key, None) is not None for key in _QUIESCENT)
                    or memory.blocked_recovery is None
                    or memory.blocked_recovery['source_revision'] != source_revision
                    or memory.session_id != failure.get('session_id')
                    or memory.last_tick != failure.get('factorio_tick')
                    or memory.planner_fault_recovery is not None):
                raise ValueError("Planner failure checkpoint is not the exact quiescent running boundary")
            current_rows = [row for row in memory.blocked_recovery['attempts']
                            if row['source_revision'] == source_revision]
            if not current_rows or any(row.get('outcome', 'pending') in {'pending', 'provider_blocked'}
                                       for row in current_rows):
                raise ValueError("Planner boundary retains an unresolved current-source selection")
            proposal = copy(memory)
            proposal.planner_fault_recovery = {
                'kind': EVENT, 'schema': 1, 'reason': REASON,
                'execution_id': execution_id, 'owner_run_id': owner_run_id,
                'source_revision': deepcopy(source_revision), 'owner_sha256': owner_sha256,
                **pins, 'prior_state_sha256': digest_json(asdict(memory)),
                'failures_sha256': digest_json(memory.failures), 'tick': memory.last_tick}
            proposal.status, proposal.reason = 'blocked', REASON
            validate_record(proposal)
            if Path(checkpoint).read_bytes() != raw:
                raise ValueError("Planner checkpoint changed during reconciliation preparation")
            _recheck_research(source, capture, MAX_RECORD_BYTES)
            require_writer_lock(lock_fd, lock_path)
            return proposal
    except BaseException:
        index = getattr(memory, '_blocked_recovery_archive_index', None)
        if index is not None:
            index.close()
        raise
