"""Paired fixture captures must represent separate invocations."""
import json
from copy import deepcopy

import pytest

from jev_factorio import integration_evidence as report
from test_integration_evidence import paired, files


def change_source(arm):
    rows, trial, _, _ = arm
    trial['expected_commit'] = '2' * 40
    trial['expected_source_sha256'] = '3' * 64
    for row in rows:
        row['code_revision'] = {'commit': trial['expected_commit'],
                                'source_sha256': trial['expected_source_sha256']}


def compare_rows(arms):
    baseline, treatment = arms
    first = report.analyze_rows(*baseline)
    second = report.analyze_rows(*treatment)
    assert first['integrity_checks_passed'], first['issues']
    assert second['measurement_checks_passed'], second['issues']
    return first, second, report.compare(first, second, baseline[1], treatment[1])


def test_relabelled_source_does_not_hide_reused_invocation(tmp_path):
    baseline, _ = paired()
    treatment = deepcopy(baseline)
    treatment[1]['arm'] = 'treatment'
    change_source(treatment)
    first, second, result = compare_rows((baseline, treatment))
    assert first['evidence_sha256'] != second['evidence_sha256']
    assert first['input_binding_sha256'] != second['input_binding_sha256']
    assert first['invocation_sha256'] == second['invocation_sha256']
    assert 'reused_capture_or_invocation' in result['issues']
    assert not result['paired_measurement_checks_passed']
    file_result = report.compare_files(files(tmp_path / 'baseline', baseline),
                                       files(tmp_path / 'treatment', treatment))
    assert 'reused_capture_or_invocation' in file_result['issues']
    assert not file_result['paired_measurement_checks_passed']
    assert 'baseline-process' not in json.dumps([first, second, result, file_result])


@pytest.mark.parametrize('legacy_arms', [(0,), (1,), (0, 1)])
def test_legacy_reports_cannot_be_compared_with_new_hashes(legacy_arms):
    baseline, _ = paired()
    treatment = deepcopy(baseline)
    treatment[1]['arm'] = 'treatment'
    change_source(treatment)
    arms = (baseline, treatment)
    reports = [report.analyze_rows(*arm) for arm in arms]
    assert reports[0]['evidence_sha256'] != reports[1]['evidence_sha256']
    assert reports[0]['invocation_sha256'] == reports[1]['invocation_sha256']
    for index in legacy_arms:
        reports[index]['schema'] = 'jev-factorio.integration-evidence.v1'
        reports[index]['invocation_sha256'] = report.sha256(
            report.canonical(report._identity(arms[index][0][0])))
    with pytest.raises(ValueError, match='Report is not bound'):
        report.compare(*reports, baseline[1], treatment[1])


def test_distinct_invocation_can_compare_different_source():
    arms = paired(stalled_baseline=True)
    change_source(arms[1])
    first, second, result = compare_rows(arms)
    assert first['invocation_sha256'] != second['invocation_sha256']
    assert result['paired_measurement_checks_passed'], result['issues']
    assert result['science_rate_ratio'] is None
    assert result['native_acceptance'] == 'not_accepted'
    assert not result['deployment_authorized'] and not result['causal_improvement_proven']


def test_capacity_comparison_still_requires_fixed_source():
    arms = paired()
    for arm in arms:
        arm[1]['comparison_axis'] = 'capacity'
    arms[1][1]['capacity_profile_sha256'] = '1' * 64
    assert compare_rows(arms)[2]['paired_measurement_checks_passed']
    change_source(arms[1])
    result = compare_rows(arms)[2]
    assert 'uncontrolled_pair_difference' in result['issues']
    assert not result['paired_measurement_checks_passed']


@pytest.mark.parametrize('field,value', [('code_revision', {'commit': '2' * 40, 'source_sha256': '3' * 64}),
                                         ('policy', 'different-policy')])
def test_within_arm_treatment_changes_remain_rejected(field, value):
    arm = paired()[1]
    arm[0][4][field] = value
    result = report.analyze_rows(*arm)
    assert 'mixed_invocation_or_treatment' in result['issues']
    assert not result['integrity_checks_passed']
