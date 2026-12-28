"""Synthetic operator review artifacts; no host capacity is inspected."""

import json

import pytest

from jev_factorio.capacity_audit import allocation_plan, parse_cpu_max


def current_from_row(row):
    parsed = parse_cpu_max(row)
    return {key: parsed[key] for key in ('quota_us', 'period_us')}


@pytest.mark.parametrize('row,period', [('max 100000\n', 100000), ('max 1000', 1000)])
@pytest.mark.parametrize('headroom', [None, 100])
def test_unlimited_review_retains_rollback_and_cannot_establish_increase(row, period, headroom):
    current = current_from_row(row)
    expected = {'quota_us': None, 'period_us': period}
    plan = allocation_plan(current, intended_cpus=2, advertised_vcpus=4,
                           headroom_cpus=headroom)

    assert plan['proposed'] == {'quota_us': 2 * period, 'period_us': period}
    assert plan['additional_cpu_equivalents'] is None
    assert plan['declared_headroom_cpus'] == headroom
    assert plan['preconditions_satisfied'] is False
    assert plan['apply_authorized'] is False
    current.update(quota_us=1000, period_us=1000000)
    assert plan['current'] == expected
    assert plan['rollback'] == expected
    restored = json.loads(json.dumps(plan, allow_nan=False))
    assert restored['current'] == expected
    assert restored['rollback'] == expected
    assert restored['additional_cpu_equivalents'] is None
    assert restored['preconditions_satisfied'] is False
    assert restored['apply_authorized'] is False


@pytest.mark.parametrize('intended,proposed_quota', [(2, 200000), (1, 100000)])
@pytest.mark.parametrize('headroom,passes', [(None, False), (0, True)])
def test_finite_nonincrease_requires_explicit_headroom(intended, proposed_quota, headroom, passes):
    current = current_from_row('200000 100000\n')
    expected = {'quota_us': 200000, 'period_us': 100000}
    kwargs = {} if headroom is None else {'headroom_cpus': headroom}
    plan = allocation_plan(current, intended_cpus=intended, advertised_vcpus=4, **kwargs)

    assert plan['proposed'] == {'quota_us': proposed_quota, 'period_us': 100000}
    assert plan['additional_cpu_equivalents'] == 0
    assert plan['declared_headroom_cpus'] == headroom
    assert plan['preconditions_satisfied'] is passes
    assert plan['apply_authorized'] is False
    current.update(quota_us=300000, period_us=200000)
    assert plan['current'] == expected
    assert plan['rollback'] == expected
