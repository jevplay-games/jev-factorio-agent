"""Runtime evidence must hold throughout each matched measurement arm."""
from copy import deepcopy

import pytest

from jev_factorio.campaign_report import analyze, compare
from test_campaign_report import records, write


@pytest.mark.parametrize('snapshots,checked', [
    (('after_state',), 'after_state'),
    (('state',), 'state'),
    (('state', 'after_state'), 'state'),
    (('state', 'after_state'), 'after_state'),
])
@pytest.mark.parametrize('case,value,eligible', [
    ('speed', True, False), ('speed', None, False), ('speed', '1', False),
    ('speed', [1], False), ('speed', 0, False), ('speed', 2, False), ('speed', 1, True),
    ('speed', 1.0, True), ('runtime', True, False), ('runtime', None, False),
    ('runtime', 'runtime', False), ('runtime', [], False),
    ('missing_runtime', None, False), ('session_id', 'other', False),
    ('tick_paused', True, False), ('tick_paused', 0, False),
    ('missing_pause', None, False), ('missing_speed', None, False),
])
def test_middle_runtime_observation_controls_measurement_and_comparison(
        tmp_path, snapshots, checked, case, value, eligible):
    baseline_rows = records()
    treatment_rows = records()
    for row in treatment_rows:
        row['campaign_treatment']['lead_time_supply'] = False
        if 'state' in snapshots:
            row['state'] = deepcopy(row['after_state'])
        if 'after_state' not in snapshots:
            del row['after_state']
    factory = treatment_rows[1][checked]['factory']
    if case == 'runtime':
        factory['acceptance_runtime'] = value
    elif case == 'missing_runtime':
        factory.pop('acceptance_runtime')
    elif case == 'missing_pause':
        factory['acceptance_runtime'].pop('tick_paused')
    elif case == 'missing_speed':
        factory['acceptance_runtime'].pop('speed')
    else:
        factory['acceptance_runtime'][case] = value

    baseline = analyze(write(tmp_path / 'baseline.jsonl', baseline_rows))
    treatment = analyze(write(tmp_path / 'treatment.jsonl', treatment_rows))
    assert baseline['measurement_eligible']
    assert treatment['measurement_eligible'] is eligible
    assert ('normal_speed_native_runtime' in treatment['issues']) is not eligible
    assert treatment['timing_seconds'] == baseline['timing_seconds']
    assert treatment['science_consumed_per_actor_minute'] == baseline['science_consumed_per_actor_minute']
    save = tmp_path / 'initial.zip'
    save.write_bytes(b'same initial save')
    for left, right in ((baseline, treatment), (treatment, baseline)):
        result = compare(left, right, save, save)
        assert result['comparison_eligible'] is eligible
        assert ('ineligible_measurement_arm' in result['issues']) is not eligible
        assert not result['deployment_authorized']
        assert not result['native_acceptance_proven']


def test_runtime_validation_does_not_relax_source_requirements(tmp_path):
    rows = records()
    for row in rows:
        row['code_revision'] = None
    rows[1]['after_state']['factory']['acceptance_runtime']['speed'] = 1.0
    report = analyze(write(tmp_path / 'missing-source.jsonl', rows))
    assert not report['measurement_eligible']
    assert 'source_revision_required' in report['issues']
    assert 'normal_speed_native_runtime' not in report['issues']


@pytest.mark.parametrize('snapshot', ['state', 'after_state'])
def test_ordered_snapshots_still_check_each_runtime(tmp_path, snapshot):
    from test_check_campaign_snapshot_order import rows, report

    data = rows()
    data[1][snapshot]['factory']['acceptance_runtime']['speed'] = True
    result, _ = report(tmp_path, data)
    assert not result['measurement_eligible']
    assert 'normal_speed_native_runtime' in result['issues']

    data[1]['state']['tick'] = data[1]['tick'] = 14
    with pytest.raises(ValueError, match='regression'):
        report(tmp_path, data)


def test_invalid_initial_runtime_still_checks_row_timings(tmp_path):
    rows = records()
    middle = rows[1]
    middle['state'] = deepcopy(middle['after_state'])
    middle['state']['factory']['acceptance_runtime']['speed'] = True
    path = tmp_path / 'capture.jsonl'

    result = analyze(write(path, rows))
    assert 'normal_speed_native_runtime' in result['issues']
    assert result['timing_seconds']['phase:observe']['count'] == 3

    middle['phases'][0]['seconds'] = True
    with pytest.raises(ValueError, match='Invalid timing duration'):
        analyze(write(path, rows))
