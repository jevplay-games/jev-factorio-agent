"""Paired campaign reports preserve uncertainty from damaged science counters."""
from copy import deepcopy
import json

import pytest

from jev_factorio.campaign_report import analyze, compare
from test_campaign_report import records


def write(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    return path


def pair():
    baseline = records()
    treatment = records()
    for row in treatment:
        row['campaign_treatment']['lead_time_supply'] = False
    return baseline, treatment


@pytest.mark.parametrize('damaged_arm', ['baseline', 'treatment'])
@pytest.mark.parametrize('damage,expected_issue', [
    ('missing_intermediate', 'consumed'),
    ('decrease_then_recovery', 'counter_regression:consumed'),
])
def test_paired_counter_damage_keeps_comparison_ineligible(
        tmp_path, damaged_arm, damage, expected_issue):
    baseline_rows, treatment_rows = pair()
    damaged_rows = baseline_rows if damaged_arm == 'baseline' else treatment_rows
    factory = damaged_rows[1]['after_state']['factory']
    if damage == 'missing_intermediate':
        factory.pop('consumed')
    else:
        damaged_rows[0]['after_state']['factory']['consumed']['chemical-science-pack'] = 20
        factory['consumed']['chemical-science-pack'] = 10
        damaged_rows[2]['after_state']['factory']['consumed']['chemical-science-pack'] = 30

    baseline = analyze(write(tmp_path / 'baseline.jsonl', baseline_rows))
    treatment = analyze(write(tmp_path / 'treatment.jsonl', treatment_rows))
    baseline_save = tmp_path / 'baseline-initial.zip'
    treatment_save = tmp_path / 'treatment-initial.zip'
    baseline_save.write_bytes(b'matching initial save')
    treatment_save.write_bytes(b'matching initial save')
    result = compare(baseline, treatment, baseline_save, treatment_save)

    damaged = result[damaged_arm]
    assert expected_issue in damaged['issues']
    assert damaged['science_consumed_per_actor_minute'] is None
    assert damaged['science_consumed_per_decision'] is None
    assert not result['comparison_eligible']
    assert result['metrics']['science_consumed_per_actor_minute']['difference'] is None
    assert result['metrics']['science_consumed_per_decision']['difference'] is None
    assert not result['deployment_authorized']
    assert not result['native_acceptance_proven']


def test_clean_matched_pair_has_concrete_science_rates_and_differences(tmp_path):
    baseline_rows, treatment_rows = pair()
    for row in treatment_rows:
        row['after_state']['factory']['consumed']['chemical-science-pack'] *= 2
    baseline = analyze(write(tmp_path / 'baseline.jsonl', baseline_rows))
    treatment = analyze(write(tmp_path / 'treatment.jsonl', treatment_rows))
    baseline_save = tmp_path / 'baseline-initial.zip'
    treatment_save = tmp_path / 'treatment-initial.zip'
    baseline_save.write_bytes(b'matching initial save')
    treatment_save.write_bytes(b'matching initial save')

    result = compare(baseline, treatment, baseline_save, treatment_save)

    assert result['comparison_eligible']
    assert baseline['science_consumed_per_actor_minute'] == 1
    assert treatment['science_consumed_per_actor_minute'] == 2
    assert result['metrics']['science_consumed_per_actor_minute']['difference'] == 1
    assert result['metrics']['science_consumed_per_decision']['difference'] == 15
    assert not result['deployment_authorized']
    assert not result['native_acceptance_proven']
