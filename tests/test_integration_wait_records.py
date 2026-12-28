"""Integration reports retain blocked waits in compact gameplay evidence."""
import json
from copy import deepcopy
from hashlib import sha256

import pytest

from integration_evidence_fixtures import evidence
from jev_factorio import integration_evidence
from jev_factorio.acceptance_io import records
from jev_factorio.wait_record_codec import Encoder, MARKER, encode_line, persistent_wait


WAIT_INDEX = 15


def write_capture(tmp_path, *, blocked):
    rows, trial, initial, final = evidence()
    # A large unchanged observation makes the codec's actual savings threshold
    # independent of incidental changes in the integration fixture's counters.
    for row in rows:
        row['observation_context'] = {'facts': ['unchanged fixture evidence'] * 400}
    if blocked:
        rows[WAIT_INDEX].update(
            status='blocked', model_call=False,
            persistent_recovery={'phase': 'waiting_for_changed_game_evidence',
                                 'next_observation_seconds': 8.0},
        )
    assert rows[WAIT_INDEX + 1]['status'] == 'running'
    assert rows[WAIT_INDEX]['model_call'] is False

    paths = {}
    for name, value in (('trial', trial), ('initial', initial), ('final', final)):
        paths[name] = tmp_path / (name + '.json')
        paths[name].write_text(json.dumps(value), encoding='utf-8')
    paths['full'] = tmp_path / 'full.jsonl'
    paths['full'].write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    paths['compact'] = tmp_path / 'compact.jsonl'
    encoder = Encoder('gameplay')
    wire = []
    with paths['compact'].open('wb') as stream:
        for row in rows:
            prepared = encoder.prepare(row, wait=persistent_wait(row, 'gameplay'))
            line = encode_line(prepared)
            assert stream.write(line) == len(line)
            encoder.commit(prepared, len(line))
            wire.append(prepared.wire)
    return paths, rows, wire


def analyze(paths, name):
    return integration_evidence.analyze(paths[name], paths['trial'], paths['initial'], paths['final'])


def test_blocked_interior_wait_survives_compaction_and_running_control(tmp_path):
    paths, rows, wire = write_capture(tmp_path, blocked=True)
    assert persistent_wait(rows[WAIT_INDEX], 'gameplay')
    assert MARKER in wire[WAIT_INDEX]
    assert MARKER not in json.loads(paths['full'].read_text().splitlines()[WAIT_INDEX])
    assert records(paths['compact'].read_bytes()) == rows
    full, compact = analyze(paths, 'full'), analyze(paths, 'compact')
    assert 'controller_or_route_failure' in full['issues']
    assert not full['integrity_checks_passed']
    assert not full['measurement_checks_passed']
    for key in ('issues', 'outcome_gaps', 'integrity_checks_passed',
                'measurement_checks_passed', 'records', 'window', 'science',
                'transport', 'timing', 'model_calls', 'native_acceptance', 'evidence_sha256'):
        assert compact[key] == full[key], key
    assert full['science']['delivered_by_new_owned_lab_receipts'] == 62
    assert full['science']['force_consumed_with_single_owned_lab'] == 62
    for name, result in (('full', full), ('compact', compact)):
        assert result['inputs_sha256']['gameplay'] == sha256(paths[name].read_bytes()).hexdigest()
    assert full['inputs_sha256']['gameplay'] != compact['inputs_sha256']['gameplay']
    assert full['raw_inputs_binding_sha256'] != compact['raw_inputs_binding_sha256']

    control_dir = tmp_path / 'control'
    control_dir.mkdir()
    control, _, control_wire = write_capture(control_dir, blocked=False)
    assert MARKER not in control_wire[WAIT_INDEX]
    result = analyze(control, 'compact')
    control_full = analyze(control, 'full')
    assert result['issues'] == control_full['issues']
    assert result['science'] == control_full['science']
    assert result['measurement_checks_passed'] == control_full['measurement_checks_passed']
    assert result['integrity_checks_passed'], result['issues']
    assert result['measurement_checks_passed'], result['issues']
    assert 'controller_or_route_failure' not in result['issues']
    assert result['science'] == full['science']


@pytest.mark.parametrize('damage', ['missing_anchor', 'corrupt_reference'])
def test_unreconstructable_wait_cannot_produce_report(tmp_path, damage):
    paths, _, wire = write_capture(tmp_path, blocked=True)
    assert MARKER in wire[WAIT_INDEX]
    damaged = deepcopy(wire)
    if damage == 'missing_anchor':
        del damaged[WAIT_INDEX - 1]
    else:
        damaged[WAIT_INDEX][MARKER]['anchor_sha256'] = '0' * 64
    paths['compact'].write_text(''.join(json.dumps(row) + '\n' for row in damaged), encoding='utf-8')
    with pytest.raises(ValueError, match='unreconstructable'):
        analyze(paths, 'compact')
