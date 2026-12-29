"""Paired useful-item rates use exact counter values, not rounded quotients."""
import pytest

from test_acceptance_review import compare, reports


@pytest.mark.parametrize('label', ['production_delta', 'consumption_delta'])
@pytest.mark.parametrize(
    'baseline,treatment,base_ticks,treatment_ticks,regressed',
    [
        (2**53, 2**53 - 1, 108000, 108000, True),
        (2**53, 2**54 - 1, 108000, 216000, True),
        (2**53, 2**54, 108000, 216000, False),
        (2**53, 2**54 + 1, 108000, 216000, False),
        (2**53 + 1, 2**53 + 1, 108000.0, 108000, False),
        (2**53 + 1, 2**53 + 1, 108000, 108000.0, False),
        (2**53 + 1, 2**53, 108000.0, 108000, True),
        (2**53, 2**53 + 1, 108000, 108000.0, False),
        (2**53 + 1, 2 * (2**53 + 1), 108000.5, 216001, False),
        (0.1, 0.3, 1, 3, True),
        (0.5, 1.0, 1, 2, False),
        (0.5, 1.25, 1, 2, False),
    ],
)
def test_exact_rates(monkeypatch, label, baseline, treatment, base_ticks, treatment_ticks, regressed):
    data = reports()
    data['baseline1']['native_ticks'] = base_ticks
    data['treatment1']['native_ticks'] = treatment_ticks
    # Keep the other output rate equal across unequal horizons.
    other = 'consumption_delta' if label == 'production_delta' else 'production_delta'
    data['baseline1'][other]['pack'] = base_ticks
    data['treatment1'][other]['pack'] = treatment_ticks
    data['baseline1'][label]['pack'] = baseline
    data['treatment1'][label]['pack'] = treatment
    result = compare(monkeypatch, data)
    pair = result['pairs'][1]
    assert (label + '_rate_regressed' in pair['issues']) is regressed
    assert pair['passed'] is (not regressed)
    assert result['measurement_checks_passed'] is (not regressed)
    assert ('three_valid_matched_pairs_required' in result['issues']) is regressed


@pytest.mark.parametrize('label', ['production_delta', 'consumption_delta'])
@pytest.mark.parametrize('arm', ['baseline1', 'treatment1'])
@pytest.mark.parametrize('value', [None, 0])
def test_missing_or_zero_output_is_ineligible(monkeypatch, label, arm, value):
    data = reports()
    data[arm][label] = {} if value is None else {'pack': value}
    result = compare(monkeypatch, data)
    assert 'missing_or_zero_' + label in result['pairs'][1]['issues']
    assert not result['pairs'][1]['passed']
    assert not result['measurement_checks_passed']


@pytest.mark.parametrize('arm', ['baseline1', 'treatment1'])
def test_zero_horizon_is_ineligible(monkeypatch, arm):
    data = reports()
    data[arm]['native_ticks'] = 0
    result = compare(monkeypatch, data)
    assert 'zero_simulation_horizon' in result['pairs'][1]['issues']
    assert not result['pairs'][1]['passed']
    assert not result['measurement_checks_passed']
