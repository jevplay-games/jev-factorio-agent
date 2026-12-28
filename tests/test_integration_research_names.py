"""Completion observations cannot manufacture sustained science progress."""
import json
import subprocess
import sys

import pytest

from integration_evidence_fixtures import evidence
from jev_factorio.integration_evidence import analyze_rows


def stalled():
    args = evidence()
    for row in args[0]:
        for boundary in ('state', 'after_state'):
            row[boundary]['researched'] = ['automation']
            row[boundary]['factory']['research_progress'] = 0
    return args


def test_consumption_without_progress_is_not_sustained():
    result = analyze_rows(*stalled())
    assert result['science']['force_consumed_with_single_owned_lab'] > 0
    assert 'sustained_science_progress_missing' in result['issues']
    assert not result['measurement_checks_passed']
    assert result['native_acceptance'] == 'not_accepted'
    assert not result['deployment_authorized']


def test_spurious_blank_completions_cannot_turn_stall_into_progress():
    args = stalled()
    for i, row in enumerate(args[0]):
        row['state']['researched'] = ['automation'] + [' ' * n for n in range(1, i)]
        row['after_state']['researched'] = ['automation'] + [' ' * n for n in range(1, i + 1)]
    args[0][-1]['after_state']['researched'].append('fluid-handling')
    with pytest.raises(ValueError, match='Invalid research completion evidence'):
        analyze_rows(*args)


@pytest.mark.parametrize('boundary', ['state', 'after_state'])
@pytest.mark.parametrize('names', [
    ['automation', ''], ['automation', '  \t'], ['automation', '---'],
    ['automation', 'automation'], ['automation', 1], ['x' * 129],
    ['x'] * 4097,
])
def test_invalid_completion_at_each_boundary(boundary, names):
    args = stalled()
    args[0][4][boundary]['researched'] = names
    # A clean later after-state cannot erase a malformed intermediate before-state.
    with pytest.raises(ValueError, match='Invalid research completion evidence'):
        analyze_rows(*args)


def test_empty_completion_lists_and_reordered_names_are_valid():
    args = evidence()
    for i, row in enumerate(args[0]):
        for boundary in ('state', 'after_state'):
            row[boundary]['researched'] = [] if i == 0 else (
                ['automation', 'logistics'] if i % 2 else ['logistics', 'automation'])
    args[0][-1]['after_state']['researched'].append('fluid-handling')
    result = analyze_rows(*args)
    assert result['measurement_checks_passed'], result['issues']
    assert result['native_acceptance'] == 'not_accepted'
    assert not result['deployment_authorized']


def test_real_completion_is_a_milestone():
    result = analyze_rows(*evidence())
    assert result['measurement_checks_passed'], result['issues']
    assert result['native_acceptance'] == 'not_accepted'
    assert not result['deployment_authorized']


def test_cli_rejects_blank_completion_without_disclosing_names(tmp_path):
    rows, trial, initial, final = stalled()
    rows[4]['after_state']['researched'] = ['private-research-name', '']
    paths = [tmp_path / name for name in ('gameplay', 'trial', 'initial', 'final', 'output')]
    paths[0].write_text(''.join(json.dumps(row) + '\n' for row in rows))
    for path, value in zip(paths[1:4], (trial, initial, final)):
        path.write_text(json.dumps(value))
    proc = subprocess.run([sys.executable, '-m', 'jev_factorio.integration_evidence',
                           '--gameplay', str(paths[0]), '--trial', str(paths[1]),
                           '--initial-checkpoint', str(paths[2]), '--final-checkpoint', str(paths[3]),
                           '--output', str(paths[4])], capture_output=True, text=True)
    assert proc.returncode == 2
    assert 'private-research-name' not in proc.stdout + proc.stderr
    assert 'Integration evidence invalid' in proc.stderr
    assert not paths[4].exists()
