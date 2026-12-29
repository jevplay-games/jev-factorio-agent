"""A malformed monitor input stays visible and cannot manufacture progress."""

from copy import deepcopy
import json

import pytest

from jev_factorio import progress_watch


RAW_MARKER = 'RAW_ADAPTER_PAYLOAD'
NOW = 1000
HUGE = 10 ** 400


def sample(**changes):
    return {
        'session_id': 'campaign', 'at': NOW, 'progress_tick': 80,
        'last_progress_at': 700, 'checkpoint_status': 'running',
        'owner_phase': 'running', 'owner_alive': True, 'child_alive': True,
        **changes,
    }


@pytest.fixture
def poll(monkeypatch, tmp_path):
    def run(payload, *, now=NOW):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        monkeypatch.setattr(progress_watch.time, 'time', lambda: now)
        monkeypatch.setattr(progress_watch, 'probe_output', lambda probe, timeout: raw)
        return progress_watch.run_once(['test adapter'], None, tmp_path, 'campaign')

    return run


def assert_visible_warning(state, tmp_path, capsys):
    assert state['attention'] is True
    assert state['automatic_recovery_allowed'] is False
    assert state['banner']
    stored = (tmp_path / 'status.json').read_text()
    journal = (tmp_path / 'transitions.jsonl').read_text()
    captured = capsys.readouterr()
    assert json.loads(stored) == state
    assert json.loads(journal.splitlines()[-1]) == state
    assert json.loads(captured.out.splitlines()[-1]) == state
    for output in (stored, journal, captured.out, captured.err):
        assert RAW_MARKER not in output


def nested_json(depth):
    return b'[' * depth + json.dumps(RAW_MARKER).encode() + b']' * depth


@pytest.mark.parametrize('stored', [
    b'["RAW_ADAPTER_PAYLOAD"]',
    b'null',
    b'{"session_id":"campaign","progress_tick":80,"progress_tick":81,"last_progress_at":999}',
    b'{"session_id":"campaign","progress_tick":80,"last_progress_at":1e999}',
    nested_json(4096),
])
def test_unusable_stored_state_can_be_replaced(stored, poll, tmp_path, capsys):
    (tmp_path / 'status.json').write_bytes(stored)
    state = poll(sample())
    assert state['status'] == 'no_progress'
    assert state['progress_tick'] == 80
    assert state['last_progress_at'] == 700
    assert_visible_warning(state, tmp_path, capsys)
    assert poll(sample(progress_tick=81, last_progress_at=NOW))['status'] == 'progressing'


@pytest.mark.parametrize('retained', [
    {'at': HUGE, 'progress_tick': 80, 'last_progress_at': 700},
    {'progress_tick': 80, 'last_progress_at': HUGE},
    {'progress_tick': 80, 'last_progress_at': [RAW_MARKER]},
    {'progress_tick': [RAW_MARKER], 'last_progress_at': 700},
])
def test_unusable_retained_watermark_members_do_not_escape(retained, poll, tmp_path, capsys):
    (tmp_path / 'status.json').write_text(json.dumps({'session_id': 'campaign', **retained}))
    failed = poll(b'null')
    assert failed['status'] == 'unknown'
    assert_visible_warning(failed, tmp_path, capsys)
    assert poll(sample())['status'] == 'no_progress'


@pytest.mark.parametrize('updates', [
    {'checkpoint_status': [RAW_MARKER]},
    {'checkpoint_status': {'untrusted': RAW_MARKER}},
    {'checkpoint_status': 'blocked', 'reason': [RAW_MARKER]},
    {'checkpoint_status': 'uncertain', 'reason': {'untrusted': RAW_MARKER}},
    {'at': HUGE},
    {'last_progress_at': HUGE},
    {'native_research': {'technology': 'automation', 'force_index': 1,
                         'progress': HUGE, 'observed_tick': 99}},
    {'native_smelting': {'force_index': 1, 'observed_tick': 99, 'machines': [
        {'unit_number': 1, 'recipe': [RAW_MARKER], 'role': 'recipe:iron-plate',
         'name': 'stone-furnace', 'products_finished': 1, 'crafting': True},
    ]}},
])
def test_invalid_probe_fields_remain_conservative(updates, poll, tmp_path, capsys):
    assert poll(sample())['status'] == 'no_progress'
    capsys.readouterr()
    attempted = sample(progress_tick=81, last_progress_at=NOW)
    state = poll({**attempted, **updates})
    assert state['status'] in {'unknown', 'blocked', 'uncertain'}
    assert state['progress_tick'] == 80
    assert state['last_progress_at'] == 700
    assert_visible_warning(state, tmp_path, capsys)
    assert poll(sample(progress_tick=81, last_progress_at=NOW))['status'] == 'progressing'


CRAFT = {'receipt': 'craft-1', 'requested': 20, 'finished': 8,
         'started_tick': 10, 'last_progress_tick': 30,
         'deadline_tick': 100, 'observed_tick': 40}
FURNACE = {'unit_number': 1, 'recipe': 'iron-plate', 'role': 'recipe:iron-plate',
           'name': 'stone-furnace', 'products_finished': 8, 'crafting': True}


@pytest.mark.parametrize('source', ['probe', 'stored'])
def test_oversized_furnace_counter_warns_and_recovers(source, poll, tmp_path, capsys):
    native = {'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]}
    previous = poll(sample(native_smelting=native))
    if source == 'stored':
        previous['smelting_progress']['machines'][0]['products_finished'] = HUGE
        (tmp_path / 'status.json').write_text(json.dumps(previous))
    capsys.readouterr()
    machine = {**FURNACE, 'products_finished': HUGE if source == 'probe' else 9}
    current = {'force_index': 1, 'observed_tick': 41, 'machines': [machine]}
    state = poll(sample(checkpoint_status='blocked', reason='low choice confidence',
                        progress_tick=999 if source == 'probe' else 80,
                        native_smelting=current))
    assert state['status'] == 'blocked'
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    assert state['probe_error' if source == 'probe' else 'state_error']
    assert_visible_warning(state, tmp_path, capsys)
    healthy = poll(sample(progress_tick=81, last_progress_at=NOW,
                          native_smelting={'force_index': 1, 'observed_tick': 42,
                                           'machines': [{**FURNACE, 'products_finished': 10}]}))
    assert healthy['progress_tick'] == 81 and not healthy['state_error']


def test_maximum_furnace_counter_is_valid():
    maximum = {**FURNACE, 'products_finished': 2**53 - 1}
    native = {'force_index': 1, 'observed_tick': 40, 'machines': [maximum]}
    retained = progress_watch.smelting_progress(native, None, NOW)
    assert progress_watch.smelting_progress(native, retained, NOW)['machines'][0] == {
        **maximum, 'advanced_at': None}


@pytest.mark.parametrize('field,key,identity,limit', [
    ('native_research', 'research_progress', 'force_index', 2**31 - 1),
    ('native_smelting', 'smelting_progress', 'force_index', 2**31 - 1),
    ('native_smelting', 'smelting_progress', 'unit_number', 2**53 - 1),
])
@pytest.mark.parametrize('size', ['above_limit', 'huge'])
@pytest.mark.parametrize('source', ['probe', 'stored'])
def test_oversized_native_identity_warns_and_recovers(
        field, key, identity, limit, size, source, poll, tmp_path, capsys):
    native = {'force_index': 1, 'observed_tick': 40}
    if field == 'native_research':
        native.update(technology='automation', progress=0.2)
    else:
        native['machines'] = [FURNACE]
    previous = poll(sample(**{field: native}))
    current = deepcopy(native)
    current['observed_tick'] = 41
    if field == 'native_research':
        current['progress'] = 0.3
    else:
        current['machines'][0]['products_finished'] = 9

    blocked = sample(checkpoint_status='blocked', reason='low choice confidence',
                     **{field: current})
    if source == 'probe':
        corrupt = deepcopy(current)
        blocked.update(progress_tick=999, last_progress_at=NOW)
        blocked[field] = corrupt
    else:
        corrupt = previous[key]
    record = corrupt['machines'][0] if identity == 'unit_number' else corrupt
    record[identity] = limit + 1 if size == 'above_limit' else HUGE
    if source == 'stored':
        (tmp_path / 'status.json').write_text(json.dumps(previous))
    capsys.readouterr()

    state = poll(blocked)
    assert state['status'] == 'blocked'
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    if source == 'probe':
        assert state['probe_error'] == 'invalid probe fields' and state[key] == previous[key]
    else:
        assert state['state_error'] and not state['probe_error']
        baseline = state[key]
        activity = baseline.get('machines', [baseline])[0]
        assert (activity if identity == 'unit_number' else baseline)[identity] == 1
        assert activity['advanced_at'] is None
    assert_visible_warning(state, tmp_path, capsys)

    recovered = poll(sample(progress_tick=81, last_progress_at=NOW, **{field: current}))
    assert recovered['status'] == 'progressing' and not recovered['attention']
    assert recovered['progress_tick'] == 81 and recovered['last_progress_at'] == NOW
    assert recovered[key]['observed_tick'] == 41


def test_maximum_native_identities_are_valid_for_probe_and_stored_state(poll):
    maximum_force = 2**31 - 1
    furnace = {**FURNACE, 'unit_number': 2**53 - 1}
    probe = sample(
        native_research={'force_index': maximum_force, 'observed_tick': 40,
                         'technology': 'automation', 'progress': 0.2},
        native_smelting={'force_index': maximum_force, 'observed_tick': 40,
                         'machines': [furnace]},
    )
    poll(probe)
    state = poll(probe)
    assert not state['probe_error'] and not state['state_error']
    assert state['research_progress']['force_index'] == maximum_force
    assert state['smelting_progress']['force_index'] == maximum_force
    assert state['smelting_progress']['machines'][0] == {**furnace, 'advanced_at': None}


@pytest.mark.parametrize('key', ['craft_progress', 'research_progress', 'smelting_progress'])
@pytest.mark.parametrize('probe', [b'null', sample(at=NOW - 31),
                                  sample(progress_tick=79), sample(progress_tick=None)])
def test_corrupt_native_baseline_warns_before_early_return(key, probe, poll, tmp_path, capsys):
    previous = poll(sample())
    previous[key] = [RAW_MARKER]
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    capsys.readouterr()
    state = poll(probe)
    assert state['status'] == 'unknown'
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    assert state['state_error'] and 'stored state' in state['banner']
    assert_visible_warning(state, tmp_path, capsys)
    healthy = poll(sample(progress_tick=81, last_progress_at=NOW))
    assert healthy['status'] == 'progressing' and not healthy['state_error']


@pytest.mark.parametrize('at, episode', [
    (800, {'status': 'blocked', 'blocked_since': 990}),
    (800, {'status': [RAW_MARKER], 'blocked_since': 700}),
    (800, {'status': 'uncertain', 'blocked_since': False}),
    (800, {'status': 'crafting', 'blocked_since': -1}),
    (800, {'status': 'researching'}),
    (800, {'status': 'smelting', 'blocked_since': None}),
    (800, {'status': 'progressing', 'blocked_since': 700}),
    (800, {'status': 'unknown', 'accepted_blocked_since': 990}),
    (800, {'status': 'unknown', 'accepted_blocked_since': [RAW_MARKER]}),
    (1001, {'status': 'blocked', 'blocked_since': 1001}),
])
def test_bad_block_episode_warns_once_and_restarts_age(at, episode, poll, tmp_path, capsys):
    previous = {'session_id': 'campaign', 'at': at, 'progress_tick': 80,
                'last_progress_at': 700, **episode}
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    probe = sample(checkpoint_status='blocked', reason='low choice confidence')
    state = poll(probe)
    assert state['status'] == 'blocked'
    assert state['state_error'] and 'stored state' in state['banner']
    assert state['blocked_since'] == NOW and state['blocked_age_seconds'] == 0
    assert_visible_warning(state, tmp_path, capsys)

    recovered = poll({**probe, 'at': NOW + 5}, now=NOW + 5)
    assert not recovered['state_error'] and 'stored state' not in recovered['banner']
    assert recovered['blocked_since'] == NOW and recovered['blocked_age_seconds'] == 5


@pytest.mark.parametrize('retained, current', [
    ({'craft_progress': {**CRAFT, 'finished': -1, 'last_progress_tick': -1}},
     {'background_craft': CRAFT}),
    ({'research_progress': {'technology': 'automation', 'force_index': 1,
                            'progress': -0.1, 'observed_tick': -1}},
     {'native_research': {'technology': 'automation', 'force_index': 1,
                          'progress': 0.1, 'observed_tick': 40}}),
    ({'smelting_progress': {'force_index': 1, 'observed_tick': 30, 'machines': None}},
     {'native_smelting': {'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]}}),
    ({'smelting_progress': {'force_index': 1, 'observed_tick': -1,
                            'machines': [{**FURNACE, 'products_finished': -1}]}},
     {'native_smelting': {'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]}}),
])
def test_bad_retained_counters_cannot_create_advancement(retained, current, poll, tmp_path, capsys):
    previous = {'session_id': 'campaign', 'at': NOW - 1, 'progress_tick': 80,
                'last_progress_at': 700, **retained}
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    state = poll(sample(**current))
    assert state['status'] in {'unknown', 'blocked', 'no_progress'}
    assert_visible_warning(state, tmp_path, capsys)


def test_monitor_projects_only_validated_furnace_fields(poll, tmp_path, capsys):
    machine = {**FURNACE, 'adapter_extra': {RAW_MARKER: ['raw value']}}
    state = poll(sample(native_smelting={
        'force_index': 1, 'observed_tick': 40, 'machines': [machine],
    }))
    assert state['status'] == 'no_progress'
    assert state['smelting_progress']['machines'] == [{**FURNACE, 'advanced_at': None}]
    assert_visible_warning(state, tmp_path, capsys)


@pytest.mark.parametrize('invalid_fragment', [
    b'"progress_tick":81',
    b'"extra":{"same":1,"same":2}',
    b'"extra":[NaN]',
    b'"extra":[Infinity]',
    b'"extra":[-Infinity]',
    b'"extra":[1e999]',
    pytest.param(b'"extra":' + nested_json(100), id='over-depth-limit'),
    pytest.param(b'"extra":' + nested_json(4096), id='decoder-recursion-limit'),
])
def test_invalid_probe_json_keeps_watermark_and_allows_next_poll(
        invalid_fragment, poll, tmp_path, capsys):
    assert poll(sample())['status'] == 'no_progress'
    capsys.readouterr()
    attempted = json.dumps(sample(progress_tick=81, last_progress_at=NOW)).encode()
    malformed = attempted[:-1] + b',"raw":"RAW_ADAPTER_PAYLOAD",' + invalid_fragment + b'}'
    failed = poll(malformed)
    assert failed['status'] == 'unknown'
    assert failed['probe_error']
    assert failed['progress_tick'] == 80
    assert failed['last_progress_at'] == 700
    assert_visible_warning(failed, tmp_path, capsys)
    same_tick = poll(sample(last_progress_at=NOW))
    assert same_tick['status'] == 'no_progress'
    assert same_tick['last_progress_at'] == 700
    recovered = poll(sample(progress_tick=81, last_progress_at=NOW))
    assert recovered['status'] == 'progressing'
    assert recovered['probe_error'] is None
    assert recovered['automatic_recovery_allowed'] is False


def test_failed_probes_keep_prior_watermark_across_clock_rollback(poll):
    assert poll(sample(last_progress_at=NOW - 1))['status'] == 'progressing'
    for now in (NOW - 10, NOW - 9):
        failed = poll(b'null', now=now)
        assert failed['status'] == 'unknown'
        assert failed['progress_tick'] == 80
        assert failed['last_progress_at'] == NOW - 1

    now = NOW + 120
    repeated = poll(sample(at=now, last_progress_at=now), now=now)
    assert repeated['status'] == 'no_progress'
    assert repeated['last_progress_at'] == NOW - 1


@pytest.mark.parametrize('phase, checkpoint_status, expected', [
    ('stopped_by_service_owner', 'completed', 'stopped'),
    ('stopped_by_service_owner', [RAW_MARKER], 'stopped'),
    ('running', 'completed', 'completed'),
])
def test_terminal_state_keeps_precedence(phase, checkpoint_status, expected, poll):
    state = poll(sample(owner_phase=phase, checkpoint_status=checkpoint_status,
                        child_alive=False, reason=[RAW_MARKER],
                        native_smelting={'machines': [RAW_MARKER]}))
    assert state['status'] == expected
    assert state['attention'] is True
    assert state['probe_error'] == 'invalid probe fields'
    assert 'invalid probe fields' in state['banner']
    assert state['automatic_recovery_allowed'] is False
    assert RAW_MARKER not in json.dumps(state)


@pytest.mark.parametrize('status', ['blocked', 'uncertain', 'completed'])
@pytest.mark.parametrize('field', ['background_craft', 'native_research', 'native_smelting'])
def test_checkpoint_precedence_cannot_advance_invalid_watermark(status, field, poll):
    poll(sample())
    state = poll(sample(checkpoint_status=status, reason='waiting', progress_tick=81,
                        last_progress_at=NOW, **{field: {}}))
    assert state['status'] == status
    assert state['progress_tick'] == 80
    assert state['last_progress_at'] == 700
    assert poll(sample())['status'] == 'no_progress'


def test_rollback_survives_changing_probe_errors(poll):
    poll(sample(last_progress_at=999))
    assert poll(b'null', now=990)['reason'] == 'monitor clock regressed'
    invalid = poll(sample(at=991, last_progress_at=999), now=991)
    assert invalid['reason'] == 'invalid progress evidence'
    failed = poll(b'null', now=992)
    assert failed['last_progress_at'] == 999
    repeated = poll(sample(at=1120, last_progress_at=1120), now=1120)
    assert repeated['status'] == 'no_progress'
    assert repeated['last_progress_at'] == 999


@pytest.mark.parametrize('terminal, status, reason', [
    ({'checkpoint_status': 'completed'}, 'completed', 'campaign completed'),
    ({'owner_phase': 'stopped_by_service_owner'}, 'stopped', 'stopped by service owner'),
])
def test_terminal_state_on_repeated_tick_during_rollback(terminal, status, reason, poll):
    poll(sample(last_progress_at=999, checkpoint_status='blocked'))
    assert poll(b'null', now=990)['reason'] == 'monitor clock regressed'
    probe = sample(at=991, last_progress_at=None, **terminal)
    for changed in ({'at': 960}, {'session_id': 'other'}):
        assert poll({**probe, **changed}, now=991)['status'] == 'unknown'

    state = poll(probe, now=991)
    assert (state['status'], state['reason']) == (status, reason)
    assert state['attention'] and 'monitor clock regressed' in state['banner']
    assert not state['probe_error'] and not state['automatic_recovery_allowed']
    assert (state['progress_tick'], state['last_progress_at'], state['rollback_at']) == (80, 999, 1000)
    assert state['accepted_blocked_since'] == 1000

    recovered = poll({**probe, 'at': 1000}, now=1000)
    assert (recovered['status'], recovered['reason']) == (status, reason)
    assert not recovered['attention'] and 'monitor clock regressed' not in recovered['banner']
    assert not recovered['state_error'] and recovered['accepted_blocked_since'] is None
    assert (recovered['progress_tick'], recovered['last_progress_at']) == (80, 999)


@pytest.mark.parametrize('stored', [b'["RAW_ADAPTER_PAYLOAD"]', b'{"a":1,"a":2}'])
def test_rejected_history_warns_once_despite_recent_progress(stored, poll, tmp_path, capsys):
    (tmp_path / 'status.json').write_bytes(stored)
    recent = sample(last_progress_at=NOW)
    state = poll(recent)
    assert state['probe_error'] is None
    assert 'stored state' in state['banner']
    assert len(state['banner']) <= 240
    assert_visible_warning(state, tmp_path, capsys)
    recovered = poll(recent)
    assert recovered['status'] == 'progressing'
    assert not recovered['attention'] and not recovered['banner']


@pytest.mark.parametrize('source', ['probe', 'stored'])
@pytest.mark.parametrize('levels', [64, 65])
@pytest.mark.parametrize('leaf', [b'', b'0'])
def test_container_limit_includes_root(source, levels, leaf, poll, tmp_path):
    recent = sample(last_progress_at=NOW)
    arrays = b'[' * (levels - 1) + leaf + b']' * (levels - 1)
    raw = json.dumps(recent).encode()[:-1] + b',"extra":' + arrays + b'}'
    if source == 'stored':
        (tmp_path / 'status.json').write_bytes(raw)
        state = poll(recent)
    else:
        state = poll(raw)
    assert state['attention'] is (levels > 64)
    assert bool(state['banner']) is (levels > 64)
    assert bool(state['probe_error']) is (source == 'probe' and levels > 64)


def test_rejected_timestamp_stays_rejected_until_tick_advances(poll, tmp_path):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'at': 999, 'progress_tick': 80,
        'last_progress_at': [RAW_MARKER],
    }))
    for _ in range(2):
        state = poll(sample(last_progress_at=NOW))
        assert state['status'] == 'no_progress'
        assert state['last_progress_at'] is None
    assert poll(sample(progress_tick=81, last_progress_at=NOW))['status'] == 'progressing'


@pytest.mark.parametrize('field,value', [
    ('progress_tick', [RAW_MARKER]), ('last_progress_at', [RAW_MARKER]),
    ('at', HUGE), ('rollback_at', [RAW_MARKER]),
])
def test_bad_watermark_warns_on_first_healthy_poll(field, value, poll, tmp_path):
    previous = {'session_id': 'campaign', 'at': 999, 'progress_tick': 80,
                'last_progress_at': 700, field: value}
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    state = poll(sample(last_progress_at=NOW))
    assert state['state_error'] and 'stored state' in state['banner']
    assert state['attention'] and len(state['banner']) <= 240
    if field == 'progress_tick':
        assert state['last_progress_at'] == NOW
    else:
        assert state['progress_tick'] == 80


@pytest.mark.parametrize('bad', [
    {'child_alive': []}, {'owner_alive': 'yes'},
    {'checkpoint_status': 'mystery', 'child_alive': False},
    {'checkpoint_status': 'completed', 'child_alive': []},
])
def test_stopped_precedence_cannot_save_invalid_probe(bad, poll):
    poll(sample())
    state = poll(sample(progress_tick=999, last_progress_at=NOW, **bad))
    assert state['status'] in ('stopped', 'completed')
    assert state['progress_tick'] == 80
    assert poll(sample(progress_tick=81, last_progress_at=NOW))['status'] == 'progressing'


@pytest.mark.parametrize('machines', [
    [{**FURNACE, 'products_finished': 1}, FURNACE],
    [FURNACE, {**FURNACE, 'unit_number': 2}],
    [FURNACE, {**FURNACE, 'recipe': 'copper-plate', 'role': 'recipe:copper-plate'}],
    [FURNACE, {'unit_number': 2}],
    [FURNACE] * 4,
])
def test_bad_retained_furnaces_warn_and_reset_baseline(machines, poll, tmp_path):
    previous = {'session_id': 'campaign', 'at': 999, 'progress_tick': 80,
                'last_progress_at': 700, 'smelting_progress': {
                    'force_index': 1, 'observed_tick': 30, 'machines': machines}}
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    probe = sample(checkpoint_status='blocked', reason='low choice confidence',
                   native_smelting={'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]})
    state = poll(probe)
    assert state['status'] == 'blocked'
    assert state['attention'] and 'stored state' in state['banner']
    assert state['smelting_progress']['machines'][0]['advanced_at'] is None
    assert poll(probe)['status'] == 'blocked'


def test_bad_probe_cannot_set_reset_furnace_baseline(poll, tmp_path):
    previous = {'session_id': 'campaign', 'at': 999, 'progress_tick': 80,
                'last_progress_at': 700, 'smelting_progress': {
                    'force_index': 1, 'observed_tick': 30, 'machines': [FURNACE, FURNACE]}}
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    native = {'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]}
    state = poll(sample(child_alive=[], native_smelting=native))
    assert state['status'] == 'stopped'
    assert state['smelting_progress'] is None
    healthy = poll(sample(native_smelting=native))
    assert healthy['status'] == 'no_progress'
    assert healthy['smelting_progress']['machines'][0]['advanced_at'] is None


def test_poll_uses_time_after_probe(monkeypatch, tmp_path):
    clock = NOW

    def probe_output(probe, timeout):
        nonlocal clock
        clock += 3
        return json.dumps(sample(at=clock, last_progress_at=NOW)).encode()

    monkeypatch.setattr(progress_watch.time, 'time', lambda: clock)
    monkeypatch.setattr(progress_watch, 'probe_output', probe_output)
    state = progress_watch.run_once(['test adapter'], None, tmp_path, 'campaign')
    assert state['status'] == 'progressing'
    assert state['at'] == NOW + 3
    assert state['progress_age_seconds'] == 3


@pytest.mark.parametrize('status, expected', [
    ('running', 'unknown'), ('blocked', 'blocked'), ('completed', 'completed'),
])
def test_invalid_owner_phase_cannot_replace_watermark(status, expected, poll):
    previous = poll(sample(background_craft=CRAFT))
    state = poll(sample(owner_phase=[RAW_MARKER], checkpoint_status=status,
                        reason='low choice confidence', progress_tick=999, last_progress_at=NOW,
                        background_craft={**CRAFT, 'finished': 9, 'last_progress_tick': 31}))
    assert state['status'] == expected
    assert state['attention'] is True
    assert state['progress_tick'] == 80
    assert state['craft_progress'] == previous['craft_progress']
    assert RAW_MARKER not in json.dumps(state)
    assert poll(sample(progress_tick=81, last_progress_at=NOW))['status'] == 'progressing'


def test_delayed_restart_cannot_validate_impossible_completion(poll, tmp_path):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'at': 800, 'progress_tick': 80, 'last_progress_at': 999,
    }))
    state = poll(sample())
    assert state['status'] == 'no_progress'
    assert state['state_error'] and state['rejected_progress_time']
    assert state['last_progress_at'] is None
    assert poll(sample(last_progress_at=NOW))['status'] == 'no_progress'
    assert poll(sample(progress_tick=81, last_progress_at=NOW))['status'] == 'progressing'


@pytest.mark.parametrize('field, key, baseline', [
    ('background_craft', 'craft_progress', {**CRAFT, 'finished': 0, 'last_progress_tick': 10}),
    ('native_research', 'research_progress', {
        'technology': 'automation', 'force_index': 1, 'progress': 0, 'observed_tick': 40}),
    ('native_smelting', 'smelting_progress', {
        'force_index': 1, 'observed_tick': 40, 'machines': [{**FURNACE, 'products_finished': 0}]}),
])
@pytest.mark.parametrize('invalid, at, advanced_at', [
    ('zero_counter', 999, 998), ('no_earlier_tick', 999, 998),
    ('after_poll', 999, 1000), ('after_poll', 999, 1001), ('after_poll', 990, 998),
])
def test_impossible_advancement_cannot_hide_policy_wait(
        field, key, baseline, invalid, at, advanced_at, poll, tmp_path):
    if invalid != 'zero_counter':
        if field == 'background_craft':
            baseline = {**CRAFT, 'last_progress_tick': 10 if invalid == 'no_earlier_tick' else 30}
        else:
            baseline = {**baseline, 'observed_tick': 0 if invalid == 'no_earlier_tick' else 40}
            if field == 'native_research':
                baseline['progress'] = 0.1
            else:
                baseline['machines'] = [FURNACE]
    previous = poll(sample(at=at, **{field: baseline}), now=at)
    retained = previous[key]
    retained.get('machines', [retained])[0]['advanced_at'] = advanced_at
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    probe = sample(checkpoint_status='blocked', reason='low choice confidence',
                   **{field: {**baseline, 'observed_tick': 41}})
    state = poll(probe)
    assert state['status'] == 'blocked'
    assert state['attention'] and 'stored state' in state['banner']
    clean = state[key]
    assert clean['observed_tick'] == 41
    assert clean.get('machines', [clean])[0]['advanced_at'] is None
    repeated = poll(probe)
    assert repeated['status'] == 'blocked' and not repeated['state_error']


def test_rejected_valid_timestamp_cannot_be_credited_until_tick_advances(poll, tmp_path):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'at': 999, 'progress_tick': 80,
        'last_progress_at': 999, 'rejected_progress_time': True,
    }))
    for now in (1000, 1001):
        state = poll(sample(at=now, last_progress_at=now), now=now)
        assert state['status'] == 'no_progress'
        assert state['attention'] and state['last_progress_at'] is None
        assert state['rejected_progress_time'] is True
    recovered = poll(sample(at=1002, progress_tick=81, last_progress_at=1002), now=1002)
    assert recovered['status'] == 'progressing'
    assert 'rejected_progress_time' not in recovered


@pytest.mark.parametrize('pending', ['true', None, 1, [], {}])
@pytest.mark.parametrize('status,expected', [
    ('running', 'unknown'), ('blocked', 'blocked'), ('completed', 'completed'),
])
def test_invalid_pending_keeps_watermark_and_terminal_precedence(pending, status, expected, poll):
    poll(sample())
    state = poll(sample(pending=pending, checkpoint_status=status, reason='low choice confidence',
                        progress_tick=999, last_progress_at=NOW))
    assert state['status'] == expected
    assert state['attention'] is True
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    assert poll(sample(progress_tick=81, last_progress_at=NOW))['status'] == 'progressing'


@pytest.mark.parametrize('key,field,current', [
    ('craft_progress', 'background_craft', CRAFT),
    ('research_progress', 'native_research', {
        'technology': 'automation', 'force_index': 1, 'progress': 0.1, 'observed_tick': 40}),
    ('smelting_progress', 'native_smelting', {
        'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]}),
])
@pytest.mark.parametrize('invalid', [[], 'bad', 0, False])
def test_non_object_retained_baseline_warns_and_recovers(key, field, current, invalid, poll, tmp_path):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'at': 999, 'progress_tick': 80,
        'last_progress_at': 999, key: invalid,
    }))
    state = poll(sample(last_progress_at=999, **{field: current}))
    assert state['attention'] and 'stored state' in state['banner']
    baseline = state[key]
    assert baseline.get('machines', [baseline])[0]['advanced_at'] is None
    recovered = poll(sample(last_progress_at=999, **{field: current}))
    assert recovered['status'] == 'progressing'
    assert not recovered['attention'] and not recovered['state_error']


@pytest.mark.parametrize('key,field,current,corrupt', [
    ('smelting_progress', 'native_smelting',
     {'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]}, {'machines': None}),
    ('craft_progress', 'background_craft', CRAFT, {'finished': -1}),
    ('research_progress', 'native_research',
     {'technology': 'automation', 'force_index': 1, 'progress': 0.1, 'observed_tick': 40},
     {'progress': -1}),
])
def test_baseline_reset_preserves_new_completion(key, field, current, corrupt, poll, tmp_path):
    previous = poll(sample(**{field: current}))
    previous[key].update(corrupt)
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    probe = sample(progress_tick=81, **{field: current})
    state = poll(probe)
    assert state['attention'] and 'stored state' in state['banner']
    assert state['progress_tick'] == 81 and state['last_progress_at'] == 700
    baseline = state[key]
    assert baseline.get('machines', [baseline])[0]['advanced_at'] is None
    repeated = poll({**probe, 'at': NOW + 1, 'last_progress_at': NOW + 1}, now=NOW + 1)
    assert repeated['status'] == 'no_progress' and not repeated['state_error']
    assert repeated['last_progress_at'] == 700


def test_bad_craft_baseline_preserves_independent_research_advancement(poll, tmp_path):
    research = {'technology': 'automation', 'force_index': 1,
                'progress': 0.1, 'observed_tick': 40}
    previous = poll(sample(background_craft=CRAFT, native_research=research))
    previous['craft_progress']['finished'] = -1
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    advanced = {**research, 'progress': 0.2, 'observed_tick': 41}
    state = poll(sample(background_craft=CRAFT, native_research=advanced))
    assert state['state_error'] and state['attention']
    assert state['craft_progress']['advanced_at'] is None
    assert state['research_progress']['advanced_at'] == NOW
    recovered = poll(sample(at=NOW + 1, checkpoint_status='blocked',
                            reason='low choice confidence', background_craft=CRAFT,
                            native_research=advanced), now=NOW + 1)
    assert recovered['status'] == 'researching'
    assert not recovered['state_error'] and not recovered['attention']


@pytest.mark.parametrize('field,key,baseline,replacement', [
    ('background_craft', 'craft_progress', CRAFT, {**CRAFT, 'receipt': 'craft-2'}),
    ('native_research', 'research_progress',
     {'technology': 'automation', 'force_index': 1, 'progress': 0.1, 'observed_tick': 40},
     {'technology': 'logistics', 'force_index': 1, 'progress': 0.1, 'observed_tick': 40}),
    ('native_smelting', 'smelting_progress',
     {'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]},
     {'force_index': 1, 'observed_tick': 40, 'machines': [{**FURNACE, 'unit_number': 2}]}),
])
@pytest.mark.parametrize('current_kind', ['absent', 'replacement'])
@pytest.mark.parametrize('bad_stamp', [[], 0, 1100])
def test_bad_retained_timestamp_warns_before_absence_or_replacement(
        field, key, baseline, replacement, current_kind, bad_stamp, poll, tmp_path):
    previous = poll(sample(last_progress_at=999, **{field: baseline}))
    retained = previous[key]
    target = retained.get('machines', [retained])[0]
    target['advanced_at'] = bad_stamp
    # Zero is only invalid when no earlier progress could have occurred.
    if bad_stamp == 0:
        if field == 'background_craft':
            target['finished'] = 0
        elif field == 'native_research':
            target['progress'] = 0
        else:
            target['products_finished'] = 0
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    current = replacement if current_kind == 'replacement' else None
    state = poll(sample(last_progress_at=999, **{field: current}))
    assert state['status'] == 'unknown'
    assert state['attention'] and 'stored state' in state['banner']
    clean = state[key]
    if clean is not None:
        assert clean.get('machines', [clean])[0]['advanced_at'] is None
    recovered = poll(sample(at=NOW + 1, last_progress_at=999, **{field: current}), now=NOW + 1)
    assert recovered['status'] == 'progressing' and not recovered['state_error']


@pytest.mark.parametrize('changes,expected', [
    ({'reason': []}, 'unknown'),
    ({'reason': {}, 'checkpoint_status': 'completed'}, 'completed'),
    ({'reason': False, 'owner_phase': 'stopped_by_service_owner'}, 'stopped'),
])
def test_bad_reason_preserves_watermark_and_terminal_status(changes, expected, poll):
    poll(sample())
    state = poll(sample(progress_tick=999, last_progress_at=NOW, **changes))
    assert state['status'] == expected
    assert state['attention'] is True
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    assert poll(sample(progress_tick=81, last_progress_at=NOW))['status'] == 'progressing'


@pytest.mark.parametrize('identity', [
    {}, {'session_id': [RAW_MARKER]}, {'session_id': None}, {'session_id': '  '},
])
def test_bad_stored_identity_warns_once_and_discards_history(identity, poll, tmp_path, capsys):
    (tmp_path / 'status.json').write_text(json.dumps({
        **identity, 'progress_tick': 80, 'last_progress_at': 700,
    }))
    recent = sample(last_progress_at=NOW)
    state = poll(recent)
    assert state['last_progress_at'] == NOW
    assert 'stored state' in state['banner']
    assert_visible_warning(state, tmp_path, capsys)
    recovered = poll(recent)
    assert not recovered['attention'] and not recovered['state_error']


@pytest.mark.parametrize('stored,reported', [
    ({'at': 800}, NOW),
    ({'last_progress_at': 999}, 700),
    ({'at': None, 'last_progress_at': 999}, 700),
    ({'at': RAW_MARKER, 'last_progress_at': 999}, 700),
    ({'at': -1, 'last_progress_at': 999}, 700),
    ({'rollback_at': 800, 'last_progress_at': 999}, 700),
    ({'rollback_at': -1, 'last_progress_at': 1}, 700),
])
def test_incomplete_saved_times_cannot_refresh_tick(stored, reported, poll, tmp_path, capsys):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'progress_tick': 80, **stored,
    }))
    first = poll(sample(last_progress_at=reported))
    assert first['state_error'] and 'stored state' in first['banner']
    assert_visible_warning(first, tmp_path, capsys)
    repeated = poll(sample(at=1001, last_progress_at=1001), now=1001)
    assert not repeated['state_error']
    for state in (first, repeated):
        assert state['status'] == 'no_progress' and state['attention']
        assert state['progress_tick'] == 80 and state['last_progress_at'] is None
        assert state['rejected_progress_time'] is True
    recovered = poll(sample(at=1002, progress_tick=81, last_progress_at=1002), now=1002)
    assert recovered['status'] == 'progressing' and not recovered['attention']
    assert 'rejected_progress_time' not in recovered


def test_explicit_null_allows_first_completion_time(poll, tmp_path):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'at': 800, 'progress_tick': 80, 'last_progress_at': None,
    }))
    state = poll(sample(last_progress_at=NOW))
    assert state['status'] == 'progressing' and not state['attention']
    assert state['last_progress_at'] == NOW and not state['state_error']


def test_rollback_reference_can_validate_saved_completion_without_poll_time(poll, tmp_path):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'rollback_at': 800, 'progress_tick': 80,
        'last_progress_at': 799,
    }))
    state = poll(sample(last_progress_at=NOW))
    assert state['status'] == 'no_progress' and state['last_progress_at'] == 799
    assert 'rejected_progress_time' not in state


@pytest.mark.parametrize('watermark', [
    {'last_progress_at': 700},
    {'last_progress_at': None},
    {'progress_tick': None, 'last_progress_at': 700},
    {'progress_tick': None, 'last_progress_at': 0},
])
def test_missing_or_unpaired_stored_tick_warns_once(watermark, poll, tmp_path, capsys):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'at': NOW - 1, **watermark,
    }))
    recent = sample(last_progress_at=NOW)
    state = poll(recent)
    assert state['state_error'] and 'stored state' in state['banner']
    assert_visible_warning(state, tmp_path, capsys)
    assert state['progress_tick'] == 80 and state['last_progress_at'] == NOW
    recovered = poll(recent)
    assert recovered['status'] == 'progressing'
    assert not recovered['state_error'] and not recovered['attention']


def test_explicit_null_watermark_and_probe_time_are_valid(poll):
    empty = poll(b'null')
    assert empty['progress_tick'] is None and empty['last_progress_at'] is None
    first = poll(sample(last_progress_at=None))
    assert first['status'] == 'no_progress' and not first['state_error']
    assert first['progress_tick'] == 80 and first['last_progress_at'] is None
    assert poll(sample(last_progress_at=NOW))['status'] == 'progressing'


def test_missing_probe_time_cannot_replace_watermark(poll, tmp_path, capsys):
    poll(sample())
    capsys.readouterr()
    incomplete = sample(progress_tick=999)
    del incomplete['last_progress_at']
    state = poll(incomplete)
    assert state['status'] == 'unknown' and state['reason'] == 'invalid progress evidence'
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    assert_visible_warning(state, tmp_path, capsys)
    recovered = poll(sample(progress_tick=81, last_progress_at=NOW))
    assert recovered['status'] == 'progressing' and not recovered['attention']
    assert recovered['progress_tick'] == 81 and recovered['last_progress_at'] == NOW


@pytest.mark.parametrize('key,field,current,corrupt', [
    ('craft_progress', 'background_craft', CRAFT, {'finished': -1}),
    ('research_progress', 'native_research',
     {'technology': 'automation', 'force_index': 1, 'progress': 0.1, 'observed_tick': 40},
     {'progress': -1}),
    ('smelting_progress', 'native_smelting',
     {'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]}, {'machines': None}),
])
@pytest.mark.parametrize('gap', [120, 200])
@pytest.mark.parametrize('present', [True, False])
def test_stale_corrupt_native_baseline_warns_and_resets(
        key, field, current, corrupt, gap, present, poll, tmp_path, capsys):
    previous = poll(sample(at=NOW - gap, **{field: current}), now=NOW - gap)
    previous[key].update(corrupt)
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    capsys.readouterr()
    probe = sample(**{field: current if present else None})
    state = poll(probe)
    assert state['state_error'] and 'stored state' in state['banner']
    assert_visible_warning(state, tmp_path, capsys)
    if present:
        assert state[key].get('machines', [state[key]])[0]['advanced_at'] is None
    else:
        assert state[key] is None
    assert not poll(probe)['state_error']


@pytest.mark.parametrize('terminal,expected', [
    ({'checkpoint_status': 'completed'}, 'completed'),
    ({'owner_phase': 'stopped_by_service_owner'}, 'stopped'),
])
@pytest.mark.parametrize('bad', [
    {'reason': [RAW_MARKER]}, {'native_smelting': {'machines': [RAW_MARKER]}},
    {'pending': [RAW_MARKER]}, {'owner_alive': [RAW_MARKER]},
    {'last_progress_at': [RAW_MARKER]}, {'progress_tick': [RAW_MARKER]},
    {'progress_tick': 79}, None,
])
def test_terminal_invalid_fields_warn_visibly_and_recover(terminal, expected, bad, poll, tmp_path, capsys):
    poll(sample())
    capsys.readouterr()
    probe = sample(progress_tick=81, last_progress_at=NOW, **terminal)
    if bad is None:
        probe['progress_tick'] = 80
        del probe['last_progress_at']
    else:
        probe.update(bad)
    state = poll(probe)
    assert state['status'] == expected
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    assert state['probe_error'] == 'invalid probe fields'
    assert 'invalid probe fields' in state['banner'] and len(state['banner']) <= 240
    assert_visible_warning(state, tmp_path, capsys)
    recovered = poll(sample(progress_tick=81, last_progress_at=NOW, **terminal))
    assert recovered['status'] == expected
    assert recovered['progress_tick'] == 81 and not recovered['probe_error']
    assert not recovered['attention']


@pytest.mark.parametrize('changes', [
    {'session_id': 'other'}, {'at': NOW - 31}, {'at': NOW + 3},
])
def test_incomplete_terminal_probe_requires_matching_fresh_heartbeat(changes, poll):
    poll(sample())
    probe = sample(checkpoint_status='completed', owner_phase='stopped_by_service_owner',
                   **changes)
    del probe['last_progress_at']
    state = poll(probe)
    assert state['status'] == 'unknown' and state['attention']
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700


native_cases = pytest.mark.parametrize('field,key,current,movement', [
    ('background_craft', 'craft_progress', CRAFT, {'finished': 9, 'last_progress_tick': 41}),
    ('native_research', 'research_progress',
     {'technology': 'automation', 'force_index': 1, 'progress': 0.2, 'observed_tick': 40},
     {'progress': 0.3}),
    ('native_smelting', 'smelting_progress',
     {'force_index': 1, 'observed_tick': 40, 'machines': [FURNACE]},
     {'machines': [{**FURNACE, 'products_finished': 9}]}),
])


@pytest.mark.parametrize('field,key,active,observation', [
    ('background_craft', 'craft_progress', 'crafting',
     lambda tick, count: {**CRAFT, 'observed_tick': tick, 'finished': count,
                          'last_progress_tick': 30 + count}),
    ('native_research', 'research_progress', 'researching',
     lambda tick, count: {'technology': 'automation', 'force_index': 1,
                          'observed_tick': tick, 'progress': count / 100}),
    ('native_smelting', 'smelting_progress', 'smelting',
     lambda tick, count: {'force_index': 1, 'observed_tick': tick,
                          'machines': [{**FURNACE, 'products_finished': count}]}),
])
def test_rejected_native_probe_preserves_watermark_over_regressions(
        field, key, active, observation, poll, tmp_path, capsys):
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence')
    poll({**blocked, field: observation(40, 8)})
    valid = poll({**blocked, 'at': NOW + 1, field: observation(43, 11)}, now=NOW + 1)
    assert valid['status'] == active and not valid['attention']
    capsys.readouterr()

    # The rejected poll has a plausible higher counter, which must not be saved.
    rejected = poll({**blocked, 'at': NOW + 2, 'pending': [RAW_MARKER],
                     field: observation(51, 14)}, now=NOW + 2)
    assert rejected['status'] == 'blocked' and rejected['probe_error']
    assert rejected[key] == valid[key]
    assert_visible_warning(rejected, tmp_path, capsys)
    for offset, tick, count in ((3, 44, 9), (4, 45, 10)):
        state = poll({**blocked, 'at': NOW + offset, field: observation(tick, count)},
                     now=NOW + offset)
        assert state['status'] == 'blocked' and state['attention'] and state['probe_error']
        assert state[key] == valid[key]

    recovered = poll({**blocked, 'at': NOW + 5, field: observation(46, 12)}, now=NOW + 5)
    assert recovered['status'] == active and not recovered['attention']


@pytest.mark.parametrize('rejected_probe', [
    b'null', {'at': NOW}, {'session_id': 'other'}, {'progress_tick': 79},
    {'last_progress_at': [RAW_MARKER]}, {'pending': [RAW_MARKER]},
])
def test_native_gap_uses_last_accepted_observation(rejected_probe, poll):
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence')
    research = {'technology': 'automation', 'force_index': 1, 'observed_tick': 40, 'progress': 0.2}
    original = poll({**blocked, 'native_research': research})
    for offset in (60, 119):
        now = NOW + offset
        probe = rejected_probe if isinstance(rejected_probe, bytes) else {
            **blocked, 'at': now, **rejected_probe}
        rejected = poll(probe, now=now)
        assert rejected['research_progress'] == original['research_progress']

    probe = {**blocked, 'at': NOW + 120,
             'native_research': {**research, 'observed_tick': 41, 'progress': 0.3}}
    rebased = poll(probe, now=NOW + 120)
    assert rebased['status'] == 'blocked' and rebased['attention']
    assert not rebased['probe_error'] and rebased['research_progress']['advanced_at'] is None
    assert rebased['research_progress']['observed_tick'] == 41
    recovered = poll({**probe, 'at': NOW + 121, 'native_research': {
        **research, 'observed_tick': 42, 'progress': 0.4}}, now=NOW + 121)
    assert recovered['status'] == 'researching' and not recovered['attention']


@pytest.mark.parametrize('rejected_probe, expected', [
    (b'null', 'unknown'), ({'at': 800}, 'unknown'), ({'session_id': 'other'}, 'unknown'),
    ({'progress_tick': 79}, 'unknown'), ({'last_progress_at': []}, 'unknown'),
    ({'pending': [], 'checkpoint_status': 'running'}, 'unknown'),
    ({'owner_alive': None}, 'stopped'),
])
def test_block_episode_survives_rejected_polls(rejected_probe, expected, poll):
    blocked = sample(at=800, checkpoint_status='blocked', reason='low choice confidence')
    assert poll(blocked, now=800)['blocked_since'] == 800
    rejected = rejected_probe if isinstance(rejected_probe, bytes) else {
        **blocked, 'at': 860, **rejected_probe}
    state = poll(rejected, now=860)
    assert state['status'] == expected and state['blocked_since'] is None

    resumed = poll({**blocked, 'at': 920}, now=920)
    assert (resumed['blocked_since'], resumed['blocked_age_seconds']) == (800, 120)
    ended = poll(sample(at=921), now=921)
    assert ended['blocked_since'] is None
    restarted = poll({**blocked, 'at': 922}, now=922)
    assert (restarted['blocked_since'], restarted['blocked_age_seconds']) == (922, 0)


@pytest.mark.parametrize('end_fields, status', [
    ({}, 'no_progress'),
    ({'progress_tick': 81, 'last_progress_at': NOW}, 'progressing'),
    ({'child_alive': False}, 'stopped'),
    ({'checkpoint_status': 'completed'}, 'completed'),
])
def test_saved_start_after_accepted_wait_end_warns_and_restarts_wait(
        end_fields, status, poll, tmp_path, capsys):
    blocked = sample(at=800, checkpoint_status='blocked', reason='low choice confidence')
    start = poll(blocked, now=800)['blocked_since']
    ended = poll(sample(**end_fields))
    assert ended['status'] == status and not ended['probe_error']
    assert ended['blocked_since'] is None and ended['accepted_blocked_since'] is None
    ended['accepted_blocked_since'] = start
    (tmp_path / 'status.json').write_text(json.dumps(ended))
    capsys.readouterr()

    blocked.update(progress_tick=ended['progress_tick'], last_progress_at=ended['last_progress_at'])
    state = poll({**blocked, 'at': NOW + 15}, now=NOW + 15)
    assert state['status'] == 'blocked' and not state['probe_error']
    assert state['state_error'] and 'stored state' in state['banner']
    assert state['blocked_since'] == state['accepted_blocked_since'] == NOW + 15
    assert state['blocked_age_seconds'] == 0
    assert_visible_warning(state, tmp_path, capsys)

    resumed = poll({**blocked, 'at': NOW + 30}, now=NOW + 30)
    assert not resumed['state_error'] and resumed['blocked_age_seconds'] == 15


@pytest.mark.parametrize('missing_start', [False, True])
def test_rejected_block_cannot_start_an_episode(missing_start, poll, tmp_path):
    blocked = sample(at=800, checkpoint_status='blocked', reason='low choice confidence')
    rejected = poll({**blocked, 'pending': []}, now=800)
    assert rejected['status'] == 'blocked' and rejected['probe_error']
    if missing_start:
        del rejected['accepted_blocked_since']
        (tmp_path / 'status.json').write_text(json.dumps(rejected))

    accepted = poll({**blocked, 'at': 860}, now=860)
    assert (accepted['blocked_since'], accepted['blocked_age_seconds']) == (860, 0)
    assert bool(accepted['state_error']) is missing_start


@pytest.mark.parametrize('status', ['blocked', 'uncertain'])
def test_wait_keeps_start_until_clock_catches_up(status, poll):
    waiting = sample(checkpoint_status=status, reason='waiting')
    assert poll(waiting)['blocked_since'] == NOW
    poll({**waiting, 'at': NOW + 3}, now=NOW + 3)
    assert poll(b'null', now=NOW - 10)['rollback_at'] == NOW + 3

    for offset, age in ((-9, 0), (-8, 0), (1, 1), (3, 3), (5, 5)):
        now = NOW + offset
        state = poll({**waiting, 'at': now}, now=now)
        assert not state['probe_error'] and not state['state_error']
        assert state['status'] == status
        assert state['blocked_since'] == state['accepted_blocked_since'] == NOW
        assert state['blocked_age_seconds'] == age
        assert state.get('rollback_at') == (NOW + 3 if offset < 3 else None)


def test_wait_can_end_before_clock_catches_up(poll):
    blocked = sample(checkpoint_status='blocked', reason='waiting')
    poll(blocked)
    poll(b'null', now=NOW - 10)
    poll({**blocked, 'at': NOW - 9}, now=NOW - 9)

    ended = poll(sample(at=NOW - 8), now=NOW - 8)
    assert not ended['state_error'] and ended['status'] == 'no_progress'
    assert ended['blocked_since'] is None and ended['accepted_blocked_since'] is None
    assert 'rollback_at' not in ended
    restarted = poll({**blocked, 'at': NOW - 7}, now=NOW - 7)
    assert (restarted['blocked_since'], restarted['blocked_age_seconds']) == (NOW - 7, 0)


@pytest.mark.parametrize('bad_start', [None, [RAW_MARKER], -1, NOW + 1, NOW - 1])
def test_inconsistent_accepted_wait_warns_and_keeps_displayed_start(
        bad_start, poll, tmp_path, capsys):
    blocked = sample(checkpoint_status='blocked', reason='waiting')
    previous = poll(blocked)
    previous['accepted_blocked_since'] = bad_start
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    capsys.readouterr()

    state = poll({**blocked, 'at': NOW + 30}, now=NOW + 30)
    assert state['state_error'] and 'stored state' in state['banner']
    assert state['blocked_since'] == state['accepted_blocked_since'] == NOW
    assert state['blocked_age_seconds'] == 30
    assert_visible_warning(state, tmp_path, capsys)

    resumed = poll({**blocked, 'at': NOW + 31}, now=NOW + 31)
    assert not resumed['state_error'] and resumed['blocked_since'] == NOW


@pytest.mark.parametrize('missing_start', [False, True])
def test_inconsistent_accepted_wait_recovers_future_start_during_rollback(
        missing_start, poll, tmp_path):
    blocked = sample(checkpoint_status='blocked', reason='waiting')
    poll(blocked)
    poll(b'null', now=NOW - 10)
    previous = poll({**blocked, 'at': NOW - 9}, now=NOW - 9)
    if missing_start:
        del previous['accepted_blocked_since']
    else:
        previous['accepted_blocked_since'] = None
    (tmp_path / 'status.json').write_text(json.dumps(previous))

    state = poll({**blocked, 'at': NOW - 8}, now=NOW - 8)
    assert state['state_error'] and state['rollback_at'] == NOW
    assert state['blocked_since'] == state['accepted_blocked_since'] == NOW
    assert state['blocked_age_seconds'] == 0


@native_cases
def test_missing_native_advancement_time_warns_and_resets_baseline(
        field, key, current, movement, poll, tmp_path, capsys):
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence')
    baseline = poll({**blocked, field: current})
    retained = baseline[key]
    assert retained.get('machines', [retained])[0]['advanced_at'] is None
    assert not poll({**blocked, field: current})['state_error']

    advanced = {**current, **movement, 'observed_tick': 41}
    previous = poll({**blocked, 'at': NOW + 1, field: advanced}, now=NOW + 1)
    assert previous['status'] in ('crafting', 'researching', 'smelting')
    retained = previous[key]
    del retained.get('machines', [retained])[0]['advanced_at']
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    capsys.readouterr()

    state = poll({**blocked, 'at': NOW + 2, field: advanced}, now=NOW + 2)
    assert state['status'] == 'blocked' and state['state_error']
    assert not state['probe_error'] and state['last_progress_at'] == 700
    retained = state[key]
    assert retained.get('machines', [retained])[0]['advanced_at'] is None
    assert_visible_warning(state, tmp_path, capsys)

    resumed = poll({**blocked, 'at': NOW + 3, field: advanced}, now=NOW + 3)
    assert not resumed['state_error'] and resumed['status'] == 'blocked'


@native_cases
def test_native_observation_after_saved_poll_cannot_credit_advancement(
        field, key, current, movement, poll, tmp_path, capsys):
    poll(sample(at=800, **{field: current}), now=800)
    previous = poll(sample(at=850, progress_tick=79), now=850)
    previous['native_observed_at'] = 990
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    capsys.readouterr()

    advanced = {**current, **movement, 'observed_tick': 41}
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence',
                     **{field: advanced})
    state = poll(blocked)
    assert state['status'] == 'blocked' and state['state_error']
    retained = state[key]
    assert retained['observed_tick'] == 41
    assert retained.get('machines', [retained])[0]['advanced_at'] is None
    assert_visible_warning(state, tmp_path, capsys)
    repeated = poll({**blocked, 'at': NOW + 1}, now=NOW + 1)
    assert repeated['status'] == 'blocked' and not repeated['state_error']


@pytest.mark.parametrize('legacy_state', [False, True])
def test_rollback_reference_preserves_native_baseline_and_block_episode(legacy_state, poll, tmp_path):
    research = {'technology': 'automation', 'force_index': 1, 'observed_tick': 40, 'progress': 0.2}
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence',
                     native_research=research)
    initial = poll(blocked)
    if legacy_state:
        initial.pop('accepted_blocked_since', None)
        (tmp_path / 'status.json').write_text(json.dumps(initial))
    for now in (990, 991):
        rejected = poll(b'null', now=now)
        assert rejected['research_progress'] == initial['research_progress']
        assert not rejected['state_error']

    resumed = poll({**blocked, 'at': 1001, 'native_research': {
        **research, 'progress': 0.3, 'observed_tick': 41}}, now=1001)
    assert (resumed['status'], resumed['blocked_since']) == ('researching', 1000)
    assert not resumed['state_error']


def test_invalid_saved_native_observation_time_cannot_credit_advancement(poll, tmp_path, capsys):
    research = {'technology': 'automation', 'force_index': 1, 'observed_tick': 40, 'progress': 0.2}
    poll(sample(native_research=research))
    previous = poll(sample(at=NOW + 1, pending=[]), now=NOW + 1)
    previous['native_observed_at'] = RAW_MARKER
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    capsys.readouterr()

    blocked = sample(checkpoint_status='blocked', reason='low choice confidence', at=NOW + 2,
                     native_research={**research, 'observed_tick': 41, 'progress': 0.3})
    state = poll(blocked, now=NOW + 2)
    assert state['status'] == 'blocked' and state['state_error']
    assert state['research_progress']['advanced_at'] is None
    assert_visible_warning(state, tmp_path, capsys)
    recovered = poll({**blocked, 'at': NOW + 3, 'native_research': {
        **research, 'observed_tick': 42, 'progress': 0.4}}, now=NOW + 3)
    assert recovered['status'] == 'researching' and not recovered['attention']


@native_cases
@pytest.mark.parametrize('rejected_fields', [{'pending': []}, {'at': 800}, {'progress_tick': 79}])
def test_missing_native_observation_time_after_rejection_warns_and_resets_baseline(
        field, key, current, movement, rejected_fields, poll, tmp_path, capsys):
    initial = poll(sample(at=800, **{field: current}), now=800)
    rejected_probe = sample(at=950, checkpoint_status='blocked')
    rejected = poll({**rejected_probe, **rejected_fields}, now=950)
    assert rejected[key] == initial[key]
    assert rejected.pop('native_observed_at') == 800
    (tmp_path / 'status.json').write_text(json.dumps(rejected))
    capsys.readouterr()

    advanced = {**current, **movement, 'observed_tick': 41}
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence', **{field: advanced})
    state = poll(blocked)
    assert state['status'] == 'blocked' and not state['probe_error']
    assert state['state_error'] and 'stored state' in state['banner']
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    retained = state[key]
    assert retained['observed_tick'] == 41
    assert retained.get('machines', [retained])[0]['advanced_at'] is None
    assert_visible_warning(state, tmp_path, capsys)

    resumed = poll({**blocked, 'at': NOW + 1}, now=NOW + 1)
    assert resumed['status'] == 'blocked' and not resumed['state_error']


@pytest.mark.parametrize('legacy_state', [False, True])
def test_accepted_native_observation_can_use_saved_poll_time(legacy_state, poll, tmp_path):
    research = {'technology': 'automation', 'force_index': 1, 'observed_tick': 40, 'progress': 0.2}
    previous = poll(sample(at=950, native_research=research), now=950)
    assert 'native_observed_at' not in previous
    if legacy_state:
        del previous['accepted_blocked_since']
        (tmp_path / 'status.json').write_text(json.dumps(previous))

    blocked = sample(checkpoint_status='blocked', reason='low choice confidence',
                     native_research={**research, 'observed_tick': 41, 'progress': 0.3})
    state = poll(blocked)
    assert state['status'] == 'researching' and not state['state_error'] and not state['attention']


@native_cases
@pytest.mark.parametrize('source', ['probe', 'stored'])
def test_oversized_observation_tick_preserves_block_and_recovers(
        field, key, current, movement, source, poll, tmp_path, capsys):
    # A future craft deadline leaves the observation itself as the only bad tick.
    if field == 'background_craft':
        current = {**current, 'deadline_tick': 2**53 + 1}
    previous = poll(sample(**{field: current}))
    advanced = {**current, **movement, 'observed_tick': 41}
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence',
                     progress_tick=81, last_progress_at=NOW, **{field: advanced})
    if source == 'stored':
        previous[key]['observed_tick'] = 2**53
        (tmp_path / 'status.json').write_text(json.dumps(previous))
        state = poll(blocked)
        assert state['state_error'] and not state.get('probe_error')
        assert state['progress_tick'] == 81 and state['last_progress_at'] == NOW
        assert state[key]['observed_tick'] == 41
    else:
        corrupt = {**advanced, 'observed_tick': 2**53}
        state = poll({**blocked, 'progress_tick': 999, field: corrupt})
        assert state['probe_error'] and state[key] == previous[key]
        assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    assert state['status'] == 'blocked'
    assert_visible_warning(state, tmp_path, capsys)

    recovered = poll(sample(progress_tick=81, last_progress_at=NOW, **{field: advanced}))
    assert recovered['status'] == 'progressing' and not recovered['attention']
    assert recovered['progress_tick'] == 81 and recovered[key]['observed_tick'] == 41


@native_cases
def test_maximum_native_observation_tick_is_valid(field, key, current, movement, poll):
    advanced = {**current, **movement, 'observed_tick': 2**53 - 1}
    if field == 'background_craft':
        advanced['deadline_tick'] = 2**53
    probe = sample(**{field: advanced})
    assert poll(probe)[key]['observed_tick'] == 2**53 - 1
    assert not poll(probe)['state_error']


@native_cases
@pytest.mark.parametrize('bad_at', ['999', {}, HUGE])
def test_bad_poll_time_resets_numeric_advancement(
        field, key, current, movement, bad_at, poll, tmp_path):
    previous = poll(sample(**{field: current}))
    previous['at'] = bad_at
    retained = previous[key]
    retained.get('machines', [retained])[0]['advanced_at'] = NOW - 1
    (tmp_path / 'status.json').write_text(json.dumps(previous))

    state = poll(sample(**{field: current}))
    assert state['status'] == 'unknown' and 'stored state' in state['banner']
    baseline = state[key]
    assert baseline.get('machines', [baseline])[0]['advanced_at'] is None

    advanced = {**current, **movement, 'observed_tick': 41}
    recovered = poll(sample(at=NOW + 1, **{field: advanced}), now=NOW + 1)
    assert recovered['status'] == 'progressing' and not recovered['state_error']
    record = recovered[key]
    assert record.get('machines', [record])[0]['advanced_at'] == NOW + 1


@pytest.mark.parametrize('bad_tick', [2**53, HUGE])
def test_oversized_probe_tick_preserves_watermark_and_recovers(bad_tick, poll):
    poll(sample())
    state = poll(sample(progress_tick=bad_tick, last_progress_at=NOW))
    assert state['attention'] and state['reason'] == 'invalid progress evidence'
    assert state['progress_tick'] == 80 and state['last_progress_at'] == 700
    recovered = poll(sample(progress_tick=81, last_progress_at=NOW))
    assert recovered['status'] == 'progressing' and recovered['progress_tick'] == 81


@pytest.mark.parametrize('bad_tick', [2**53, HUGE])
def test_oversized_stored_tick_is_discarded_and_recovers(bad_tick, poll, tmp_path):
    (tmp_path / 'status.json').write_text(json.dumps({
        'session_id': 'campaign', 'at': 999, 'progress_tick': bad_tick,
        'last_progress_at': 999,
    }))
    state = poll(b'null')
    assert state['state_error'] and state['attention']
    assert state['progress_tick'] is None and state['last_progress_at'] is None
    recovered = poll(sample(progress_tick=81, last_progress_at=NOW))
    assert recovered['status'] == 'progressing' and recovered['progress_tick'] == 81


def test_maximum_native_progress_tick_is_valid(poll):
    state = poll(sample(progress_tick=2**53 - 1, last_progress_at=NOW))
    assert state['status'] == 'progressing' and state['progress_tick'] == 2**53 - 1
    assert not poll(sample(progress_tick=2**53 - 1, last_progress_at=NOW))['state_error']


def test_impossible_stored_craft_requires_clean_baseline(poll, tmp_path):
    impossible = {**CRAFT, 'finished': 0, 'last_progress_tick': 30}
    previous = poll(sample())
    previous['craft_progress'] = {**impossible, 'advanced_at': None}
    (tmp_path / 'status.json').write_text(json.dumps(previous))
    advancing = {**impossible, 'finished': 1, 'last_progress_tick': 35, 'observed_tick': 41}
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence',
                     background_craft=advancing)
    state = poll(blocked)
    assert state['status'] == 'blocked' and state['attention'] and state['state_error']
    assert state['craft_progress']['advanced_at'] is None
    repeated = poll(blocked)
    assert repeated['status'] == 'blocked' and repeated['attention']
    assert repeated['craft_progress']['advanced_at'] is None
    next_craft = {**advancing, 'finished': 2, 'last_progress_tick': 36, 'observed_tick': 42}
    recovered = poll({**blocked, 'background_craft': next_craft})
    assert recovered['status'] == 'crafting' and not recovered['attention']


def test_impossible_probe_craft_requires_clean_baseline(poll):
    clean = {**CRAFT, 'finished': 0, 'last_progress_tick': 10}
    blocked = sample(checkpoint_status='blocked', reason='low choice confidence',
                     background_craft=clean)
    impossible = {**clean, 'last_progress_tick': 30}
    state = poll({**blocked, 'background_craft': impossible})
    assert state['status'] == 'blocked' and state['attention'] and state['probe_error']
    advancing = {**clean, 'finished': 1, 'last_progress_tick': 35, 'observed_tick': 41}
    baseline = poll({**blocked, 'background_craft': advancing})
    assert baseline['status'] == 'blocked' and baseline['craft_progress']['advanced_at'] is None
    next_craft = {**advancing, 'finished': 2, 'last_progress_tick': 36, 'observed_tick': 42}
    recovered = poll({**blocked, 'background_craft': next_craft})
    assert recovered['status'] == 'crafting' and not recovered['attention']
