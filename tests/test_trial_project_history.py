"""Offline project history validation against the successor contract."""
from copy import deepcopy

import pytest

from integration_evidence_fixtures import evidence
from jev_factorio.acceptance_boundaries import project_history_issues
from jev_factorio.integration_evidence import analyze_rows
from jev_factorio.acceptance_capture import capture
from jev_factorio.acceptance_io import canonical
from jev_factorio.native_acceptance import analyze
from test_native_acceptance import source_files, rewrite
from test_acceptance_regression_gates import successor_boundary
from test_successors import GROWTH


def trial_with_final_successor(tmp_path):
    args, rows = source_files(tmp_path / 'inputs', arm='treatment')
    checkpoint, record = successor_boundary()
    checkpoint['session_id'] = rows[-1]['session_id']
    factory = rows[-1]['after_state']['factory']
    native = record['after_state']['factory']
    for key in ('successors', 'input_routes', 'output_buffers', 'production_sites'):
        native[key]['session_id'] = rows[-1]['session_id']
        factory[key] = deepcopy(native[key])
    factory['entities'].update(deepcopy(native['entities']))
    rows[-1]['successor_projects'] = deepcopy(checkpoint['successor_projects'])
    rows[-1]['successor_evidence'] = deepcopy(factory['successors'])
    args['final_checkpoint'].write_bytes(canonical(checkpoint))
    return args, rows, checkpoint


@pytest.mark.parametrize('change', ['status', 'unhashable_status', 'future_start', 'boolean_unit', 'malformed'])
def test_invalid_introduction_cannot_be_hidden_by_valid_final_pair(tmp_path, change):
    args, rows, final = trial_with_final_successor(tmp_path)
    project = deepcopy(final['successor_projects'][GROWTH])
    project['status'] = 'active'
    if change == 'status': project['status'] = 'invalid'
    elif change == 'unhashable_status': project['status'] = []
    elif change == 'future_start':
        project['started_tick'] = rows[1]['after_state']['tick'] + 1
        project['deadline_tick'] = project['started_tick'] + 216000
    elif change == 'boolean_unit': project['predecessor_unit'] = True
    else: project = 'malformed'
    rows[1]['successor_projects'] = {GROWTH: project}
    for row in rows[2:-1]:
        row['successor_projects'] = deepcopy(final['successor_projects'])
    assert 'successor_project_history_invalid' in project_history_issues({}, [rows[1]], final)
    before = deepcopy((rows, final))
    rewrite(args, rows)
    capture(**args, environ={})
    result = analyze(args['output'])
    assert 'successor_project_history_invalid' in result['issues']
    assert not result['measurement_checks_passed']
    assert (rows, final) == before


def test_valid_acquisition_through_qualification():
    checkpoint, record = successor_boundary()
    project = deepcopy(checkpoint['successor_projects'][GROWTH])
    acquired = dict(project, source_unit=0, status='active')
    placed = dict(project, status='active')
    records = [dict(after_state={'tick': 1}, successor_projects={GROWTH: acquired}),
               dict(after_state={'tick': 2}, successor_projects={GROWTH: placed}), record]
    before = deepcopy((records, checkpoint))
    assert not project_history_issues({}, records, checkpoint)
    assert (records, checkpoint) == before


@pytest.mark.parametrize('bad', [None, [], 'invalid'])
def test_malformed_project_containers_are_reported(bad):
    checkpoint, record = successor_boundary()
    records = [dict(after_state={'tick': 1}, successor_projects=bad), record]
    assert 'successor_project_history_invalid' in project_history_issues({'successor_projects': bad}, records, checkpoint)


def test_no_successor_data_passes_unchanged():
    rows, trial, initial, final = evidence()
    before = deepcopy((rows, trial, initial, final))
    assert not project_history_issues(initial, rows, final)
    result = analyze_rows(rows, trial, initial, final)
    assert result['measurement_checks_passed'], result['issues']
    assert (rows, trial, initial, final) == before
