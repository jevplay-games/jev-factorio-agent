"""Synthetic observation histories do not establish native acceptance."""
from copy import deepcopy

import pytest

from jev_factorio.acceptance_capture import capture
from jev_factorio.native_acceptance import analyze
from jev_factorio.evidence_audit import measurements
from test_native_acceptance import rewrite, source_files


def report_for(tmp_path, change):
    args, rows = source_files(tmp_path / 'inputs')
    change(rows)
    rewrite(args, rows)
    capture(**args, environ={})
    return analyze(args['output'])


def assert_endpoints_and_gates(report):
    assert report['production_delta']['automation-science-pack'] == 60
    assert report['consumption_delta']['automation-science-pack'] == 60
    assert report['native_acceptance'] == 'not_accepted'
    assert report['deployment_authorized'] is False
    assert report['outstanding_review_gates']


def test_replayed_earlier_snapshot_cannot_hide_tick_regression(tmp_path):
    def change(rows):
        # A, B, A, C: the first boundary of row 1 replays row 0's start.
        rows[1]['state'] = deepcopy(rows[0]['state'])

    with pytest.raises(ValueError, match='Observation tick regressed'):
        report_for(tmp_path, change)


def test_analyzer_checks_order_even_when_metrics_are_available(tmp_path, monkeypatch):
    args, rows = source_files(tmp_path / 'inputs')
    metrics = measurements(rows)
    rows[1]['state'] = deepcopy(rows[0]['state'])
    rewrite(args, rows)
    capture(**args, environ={})
    monkeypatch.setattr('jev_factorio.native_acceptance.measurements', lambda rows: metrics)
    report = analyze(args['output'])
    assert not report['measurement_checks_passed']
    assert 'observation_order_regressed' in report['issues']
    assert_endpoints_and_gates(report)


@pytest.mark.parametrize('counter', ['produced', 'consumed'])
def test_same_tick_replay_cannot_hide_counter_rollback(tmp_path, counter):
    def change(rows):
        rows[1]['after_state'] = deepcopy(rows[0]['after_state'])
        a = rows[0]['state']
        b = deepcopy(a)
        b['factory'][counter]['automation-science-pack'] = 1
        rows[0]['after_state'] = b
        rows[1]['state'] = deepcopy(a)

    report = report_for(tmp_path, change)
    assert not report['measurement_checks_passed']
    assert ('production' if counter == 'produced' else 'consumption') + '_coverage_or_counter_regression' in report['issues']
    assert_endpoints_and_gates(report)


def test_adjacent_shared_boundaries_remain_valid(tmp_path):
    report = report_for(tmp_path, lambda rows: None)
    assert report['measurement_checks_passed'], report['issues']
    assert_endpoints_and_gates(report)


def test_distinct_same_tick_paid_changes_remain_valid(tmp_path):
    def change(rows):
        rows[1]['after_state'] = deepcopy(rows[0]['after_state'])
        b = deepcopy(rows[0]['state'])
        b['factory']['produced']['automation-science-pack'] = 1
        b['factory']['consumed']['automation-science-pack'] = 1
        b['inventory']['transport-belt'] = 1
        rows[0]['after_state'] = b
        rows[1]['state'] = deepcopy(b)

    report = report_for(tmp_path, change)
    assert report['measurement_checks_passed'], report['issues']
    assert_endpoints_and_gates(report)
