"""Numeric boundary regressions for rolling progress evidence."""
import json
import sys
from types import SimpleNamespace

import pytest

from jev_factorio.campaign_progress import ProgressMonitor, rate, science_total


class Clock:
    value = 0

    def __call__(self):
        return self.value


def state():
    return SimpleNamespace(session_id='session', tick=1, researched=[], victory=False,
                           world_kind='mock', victory_source='', factory={
                               'produced': {}, 'consumed': {},
                               'research': 'study', 'research_progress': 0})


def update(monitor, snapshot, delivered=None):
    result = monitor.update(snapshot, None, 'observe', 'running', delivered=delivered)
    json.dumps(result, allow_nan=False)
    return result


def test_huge_integer_is_unknown_and_recovers_after_window():
    clock = Clock(); monitor = ProgressMonitor(window_seconds=10, clock=clock); s = state()
    update(monitor, s)
    clock.value = 1; s.tick += 1
    s.factory['consumed'] = {'automation-science-pack': 10**400}
    s.factory['produced'] = {'iron-plate': 10**400}
    row = update(monitor, s)
    assert row['consumed_delta'] is None and row['produced_delta'] is None
    clock.value = 10; s.tick += 1
    s.factory['consumed'] = {}; s.factory['produced'] = {'iron-plate': 2}
    row = update(monitor, s)
    assert not row['no_science_consumption_alert'] and not row['no_material_progress_alert']
    clock.value = 21; s.tick += 1
    s.factory['produced']['iron-plate'] = 5
    row = update(monitor, s)
    assert row['produced_delta'] == {'iron-plate': 3}
    assert row['science_consumed_per_actor_minute'] == 0
    assert row['no_science_consumption_alert']


def test_large_finite_science_sum_is_unknown_but_plate_delta_survives():
    clock = Clock(); monitor = ProgressMonitor(window_seconds=10, clock=clock); s = state()
    update(monitor, s, {})
    clock.value = 10; s.tick += 1
    packs = {'automation-science-pack': 1e308, 'logistic-science-pack': 1e308}
    s.factory['consumed'] = packs.copy(); s.factory['produced'] = {'iron-plate': 4}
    row = update(monitor, s, packs)
    assert row['produced_delta'] == {'iron-plate': 4}
    assert row['science_consumed_per_actor_minute'] is None
    assert row['science_consumed_per_decision'] is None
    assert row['science_delivered_per_actor_minute'] is None
    assert not row['no_science_consumption_alert']


def test_tiny_interval_unrepresentable_rate_and_normal_recovery():
    clock = Clock(); monitor = ProgressMonitor(window_seconds=1, clock=clock); s = state()
    update(monitor, s, {})
    clock.value = 1e-310; s.tick += 1
    s.factory['consumed'] = {'automation-science-pack': 1}
    row = update(monitor, s, {'automation-science-pack': 1})
    assert row['science_consumed_per_actor_minute'] is None
    assert row['science_delivered_per_actor_minute'] is None
    assert row['science_consumed_per_decision'] == 1
    clock.value = 2; s.tick += 1
    s.factory['consumed']['automation-science-pack'] = 3
    row = update(monitor, s, {'automation-science-pack': 4})
    assert row['science_consumed_per_actor_minute'] == pytest.approx(60)
    assert row['science_delivered_per_actor_minute'] == pytest.approx(90)
    assert row['science_consumed_per_decision'] == 2


def test_large_rate_with_representable_result_and_bad_delivery():
    clock = Clock(); monitor = ProgressMonitor(window_seconds=1800, clock=clock); s = state()
    update(monitor, s, {})
    clock.value = 1800; s.tick += 1
    s.factory['consumed'] = {'automation-science-pack': 1e308}
    row = update(monitor, s, {'automation-science-pack': 10**400})
    assert row['science_consumed_per_actor_minute'] == pytest.approx(1e308 / 30)
    assert row['verified_lab_delivery_delta'] is None
    assert row['science_delivered_per_actor_minute'] is None


@pytest.mark.parametrize(('elapsed', 'expected'), [(10, 3e-323), (1800, None)])
def test_subnormal_science_rates(elapsed, expected):
    clock = Clock(); monitor = ProgressMonitor(window_seconds=1800, clock=clock); s = state()
    update(monitor, s, {})
    clock.value = elapsed; s.tick += 1
    packs = {'automation-science-pack': 5e-324}
    s.factory['consumed'] = packs.copy()
    row = update(monitor, s, packs)
    assert row['science_consumed_per_actor_minute'] == expected
    assert row['science_delivered_per_actor_minute'] == expected
    assert not row['no_science_consumption_alert']


def test_subnormal_per_decision_rate_is_unknown_when_it_underflows():
    assert rate(5e-324, 2) is None
    assert rate(0, 2) == 0


@pytest.mark.parametrize(('packs', 'expected'), [
    ({'automation-science-pack': 2**53 + 1, 'logistic-science-pack': 1}, 2**53 + 2),
    ({'automation-science-pack': int(sys.float_info.max), 'logistic-science-pack': 1}, None),
    ({'automation-science-pack': 2**53 + 1, 'logistic-science-pack': 1.0}, 2**53 + 2),
])
def test_science_totals_preserve_exact_counts_and_detect_overflow(packs, expected):
    clock = Clock(); monitor = ProgressMonitor(clock=clock); s = state()
    update(monitor, s, {})
    clock.value = 60; s.tick += 1
    s.factory['consumed'] = packs.copy()
    row = update(monitor, s, packs)
    assert row['science_consumed_per_decision'] == expected
    assert row['science_consumed_per_actor_minute'] == expected
    assert row['science_delivered_per_actor_minute'] == expected
    assert not row['no_science_consumption_alert']


def test_maximum_finite_science_rate_over_one_minute():
    clock = Clock(); monitor = ProgressMonitor(clock=clock); s = state()
    update(monitor, s, {})
    clock.value = 60; s.tick += 1
    packs = {'automation-science-pack': sys.float_info.max}
    s.factory['consumed'] = packs.copy()
    row = update(monitor, s, packs)
    assert row['science_consumed_per_actor_minute'] == sys.float_info.max
    assert row['science_delivered_per_actor_minute'] == sys.float_info.max


@pytest.mark.parametrize(('start', 'end'), [
    (float(2**53), 2**53 + 1),
    (2**53 + 1, float(2**53 + 2)),
])
def test_mixed_counter_types_preserve_one_pack_and_plate_gain(start, end):
    clock = Clock(); monitor = ProgressMonitor(window_seconds=60, clock=clock); s = state()
    pack = 'automation-science-pack'
    s.factory['consumed'] = {pack: start}
    s.factory['produced'] = {'iron-plate': start}
    update(monitor, s, {pack: start})
    clock.value = 60; s.tick += 1
    s.factory['consumed'] = {pack: end}
    s.factory['produced'] = {'iron-plate': end}
    row = update(monitor, s, {pack: end})
    assert row['science_consumed_per_actor_minute'] == 1
    assert row['science_consumed_per_decision'] == 1
    assert row['science_delivered_per_actor_minute'] == 1
    assert row['consumed_delta'] == row['verified_lab_delivery_delta'] == {pack: 1}
    assert row['produced_delta'] == {'iron-plate': 1}
    assert not row['no_science_consumption_alert']
    assert not row['no_material_progress_alert']


@pytest.mark.parametrize('baseline', [0.0, 0.5])
def test_mixed_counter_overflow_before_rounding_report_deltas(baseline):
    clock = Clock(); monitor = ProgressMonitor(window_seconds=60, clock=clock); s = state()
    pack = 'automation-science-pack'
    s.factory['consumed'] = {pack: baseline}
    update(monitor, s, {pack: baseline})
    clock.value = 60; s.tick += 1
    packs = {pack: int(sys.float_info.max), 'logistic-science-pack': 1}
    s.factory['consumed'] = packs
    row = update(monitor, s, packs)
    assert row['science_consumed_per_actor_minute'] is None
    assert row['science_consumed_per_decision'] is None
    assert row['science_delivered_per_actor_minute'] is None
    assert not row['no_science_consumption_alert']


@pytest.mark.parametrize('extra', [0, 1])
def test_integer_counter_limit_controls_zero_evidence_and_alerts(extra):
    clock = Clock(); monitor = ProgressMonitor(window_seconds=60, clock=clock); s = state()
    reading = int(sys.float_info.max) + extra
    packs = {'automation-science-pack': reading}
    s.factory['consumed'] = packs
    s.factory['produced'] = {'iron-plate': reading}
    update(monitor, s, packs)
    clock.value = 60; s.tick += 1
    row = update(monitor, s, packs)
    expected = {} if extra == 0 else None
    assert row['consumed_delta'] == row['verified_lab_delivery_delta'] == expected
    assert row['produced_delta'] == expected
    assert row['no_science_consumption_alert'] == (extra == 0)
    assert row['no_material_progress_alert'] == (extra == 0)


@pytest.mark.parametrize('sign', [1, -1])
def test_rate_checks_exact_range_before_rounding(sign):
    half = int(sys.float_info.max) // 2
    assert rate(sign * half, 30, 60) == sign * sys.float_info.max
    assert rate(sign * (half + 1), 30, 60) is None


@pytest.mark.parametrize('sign', [1, -1])
def test_science_total_checks_both_limits_before_rate_scaling(sign):
    limit = sign * int(sys.float_info.max)
    packs = {'automation-science-pack': limit}
    assert science_total(packs) == limit
    packs['logistic-science-pack'] = sign
    assert science_total(packs) is None
