"""Paired policy evidence uses fabricated integration captures only."""
import pytest

from jev_factorio import integration_evidence as report
from test_integration_evidence import files, paired


@pytest.mark.parametrize('axis', ['algorithm', 'capacity'])
@pytest.mark.parametrize('policy', ['hybrid', 'jev'])
@pytest.mark.parametrize('stalled', [False, True])
def test_matching_policies_remain_eligible(tmp_path, axis, policy, stalled):
    baseline, treatment = paired(stalled_baseline=stalled)
    for arm in (baseline, treatment):
        arm[1]['comparison_axis'] = axis
        for row in arm[0]:
            row['policy'] = policy
    first, second = (report.analyze_rows(*arm) for arm in (baseline, treatment))
    assert first['observed_policy'] == second['observed_policy'] == policy
    result = report.compare(first, second, baseline[1], treatment[1])
    assert result['paired_measurement_checks_passed'], result['issues']
    assert report.compare_files(files(tmp_path / 'base', baseline),
                                files(tmp_path / 'treat', treatment))['paired_measurement_checks_passed']
    assert result['native_acceptance'] == 'not_accepted'
    assert result['deployment_authorized'] is False
    if stalled:
        assert first['integrity_checks_passed']
        assert first['science']['force_consumed_with_single_owned_lab'] == 0
        assert result['science_rate_ratio'] is None


@pytest.mark.parametrize('axis', ['algorithm', 'capacity'])
@pytest.mark.parametrize('changed_arm', [0, 1])
def test_different_stable_policies_are_not_comparable(tmp_path, axis, changed_arm):
    arms = paired()
    for arm in arms:
        arm[1]['comparison_axis'] = axis
    for row in arms[changed_arm][0]:
        row['policy'] = 'jev'
    assert arms[0][1]['requested_model'] == arms[1][1]['requested_model']
    assert arms[0][1]['resolved_model'] == arms[1][1]['resolved_model']
    first, second = (report.analyze_rows(*arm) for arm in arms)
    assert first['measurement_checks_passed'] and second['measurement_checks_passed']
    result = report.compare(first, second, arms[0][1], arms[1][1])
    assert not result['paired_measurement_checks_passed']
    assert 'uncontrolled_observed_policy' in result['issues']
    file_result = report.compare_files(files(tmp_path / 'base', arms[0]),
                                       files(tmp_path / 'treat', arms[1]))
    assert 'uncontrolled_observed_policy' in file_result['issues']


@pytest.mark.parametrize('policy', [None, 'other', ['hybrid']])
def test_missing_or_invalid_policy_is_ineligible(policy):
    arms = paired()
    for row in arms[0][0]:
        if policy is None:
            row.pop('policy')
        else:
            row['policy'] = policy
    first, second = (report.analyze_rows(*arm) for arm in arms)
    assert first['observed_policy'] is None
    assert 'actual_jev_policy_not_demonstrated' in first['issues']
    result = report.compare(first, second, arms[0][1], arms[1][1])
    assert not result['paired_measurement_checks_passed']
    assert 'uncontrolled_observed_policy' in result['issues']


def test_within_arm_policy_drift_is_ineligible():
    arms = paired()
    arms[0][0][1]['policy'] = 'jev'
    first, second = (report.analyze_rows(*arm) for arm in arms)
    assert first['observed_policy'] is None
    assert 'mixed_invocation_or_treatment' in first['issues']
    result = report.compare(first, second, arms[0][1], arms[1][1])
    assert not result['paired_measurement_checks_passed']
    assert 'uncontrolled_observed_policy' in result['issues']


@pytest.mark.parametrize('policy', [None, 'other', ['hybrid']])
def test_composition_rejects_missing_or_invalid_policy_field(policy):
    baseline, treatment = paired()
    first, second = (report.analyze_rows(*arm) for arm in (baseline, treatment))
    if policy is None:
        first.pop('observed_policy', None)
    else:
        first['observed_policy'] = policy
    result = report.compare(first, second, baseline[1], treatment[1])
    assert not result['paired_measurement_checks_passed']
    assert 'uncontrolled_observed_policy' in result['issues']
