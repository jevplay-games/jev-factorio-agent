"""Predeclared paired cutoffs use deterministic, fabricated capture timings."""
import math

import pytest

from jev_factorio import integration_evidence as evidence
from test_integration_evidence import paired


@pytest.mark.parametrize(('science_limit', 'latency_limit', 'issues'), [
    (1.0, 1.0, set()),
    (math.nextafter(1.0, math.inf), 1.0, {'science_rate_regressed'}),
    (1.0, math.nextafter(1.0, 0.0), {'iteration_p95_regressed'}),
    (math.nextafter(1.0, math.inf), math.nextafter(1.0, 0.0),
     {'science_rate_regressed', 'iteration_p95_regressed'}),
])
def test_predeclared_regression_cutoffs(science_limit, latency_limit, issues):
    arms = paired()
    limits = {'min_science_rate_ratio': science_limit,
              'max_iteration_p95_ratio': latency_limit}
    for arm in arms:
        arm[1]['regression_limits'] = limits.copy()
    baseline, treatment = (evidence.analyze_rows(*arm) for arm in arms)
    for value in (baseline, treatment):
        assert value['integrity_checks_passed'], value['issues']
        assert value['measurement_checks_passed'], value['issues']
        assert value['evidence_kind'] == 'fixture'
        assert value['native_acceptance'] == 'not_accepted'
        assert value['deployment_authorized'] is False
        assert value['causal_improvement_proven'] is False
    assert baseline['invocation_sha256'] != treatment['invocation_sha256']
    result = evidence.compare(baseline, treatment, arms[0][1], arms[1][1])
    assert result['science_rate_ratio'] == 1.0
    assert result['iteration_p95_ratio'] == 1.0
    assert set(result['issues']) == issues
    assert result['paired_measurement_checks_passed'] is (not issues)
    assert result['evidence_kind'] == 'fixture'
    assert result['native_acceptance'] == 'not_accepted'
    assert result['deployment_authorized'] is False
    assert result['causal_improvement_proven'] is False


def test_stalled_baseline_does_not_hide_latency_regression():
    arms = paired(stalled_baseline=True)
    for arm in arms:
        arm[1]['regression_limits'] = {
            'min_science_rate_ratio': 1.0,
            'max_iteration_p95_ratio': math.nextafter(1.0, 0.0),
        }
    baseline, treatment = (evidence.analyze_rows(*arm) for arm in arms)
    assert baseline['integrity_checks_passed'], baseline['issues']
    assert treatment['measurement_checks_passed'], treatment['issues']
    assert baseline['invocation_sha256'] != treatment['invocation_sha256']
    for value in (baseline, treatment):
        assert value['evidence_kind'] == 'fixture'
        assert value['native_acceptance'] == 'not_accepted'
        assert value['deployment_authorized'] is False
        assert value['causal_improvement_proven'] is False
    result = evidence.compare(baseline, treatment, arms[0][1], arms[1][1])
    assert result['baseline_science_per_wall_minute'] == 0
    assert result['science_rate_ratio'] is None
    assert result['iteration_p95_ratio'] == 1.0
    assert result['issues'] == ['iteration_p95_regressed']
    assert result['paired_measurement_checks_passed'] is False
    assert result['evidence_kind'] == 'fixture'
    assert result['native_acceptance'] == 'not_accepted'
    assert result['deployment_authorized'] is False
    assert result['causal_improvement_proven'] is False
