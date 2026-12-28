"""Independent, offline checks of the synthetic steam conversion contract."""
from fractions import Fraction
from math import ceil

import pytest

from jev_factorio.planning.coal_economics import evaluate
from test_coal_economic_proof import example


def conversion_example():
    raw = example()
    power = raw['power']
    power.update({'boiler_efficiency_ppm': 800_000,
                  'generator_efficiency_ppm': 500_000,
                  'generator_units': [12, 14],
                  'boiler_stored_fuel_joules': 200_000_000})
    power['existing_loads'][0].update({'units': [13, 15], 'drain_joules_per_tick': 100})
    raw['sources'][1].update({'consumer_stored_fuel_joules_lower': 200_000_000,
                              'consumer_stored_fuel_joules_upper': 200_000_000})
    return raw


def electric_rate(raw):
    power = raw['power']
    existing = sum(len(load['units']) * (load['max_joules_per_tick'] + load['drain_joules_per_tick'])
                   for load in power['existing_loads'])
    planned = sum(raw['kit'][name] * (power[prefix + '_max_joules_per_tick']
                                      + power[prefix + '_drain_joules_per_tick'])
                  for name, prefix in [('electric-mining-drill', 'drill'), ('inserter', 'inserter')])
    return existing, planned


def fuel_fraction(raw, ticks):
    power = raw['power']
    existing, planned = electric_rate(raw)
    efficiency = (Fraction(power['boiler_efficiency_ppm'], 1_000_000)
                  * Fraction(power['generator_efficiency_ppm'], 1_000_000))
    return Fraction((existing + planned) * ticks + power['buffer_capacity_joules_upper']) / efficiency


@pytest.mark.parametrize('extra_joule', [0, 1])
def test_operating_coal_rounds_exact_boundary_and_one_joule_above(extra_joule):
    raw = conversion_example()
    power = raw['power']
    existing, planned = electric_rate(raw)
    # 2/5 conversion and 4 MJ coal make 1.6 MJ electric energy per coal.
    power['buffer_capacity_joules_upper'] = 1_600_000 - (
        (existing + planned) * raw['horizon_ticks'] % 1_600_000) + extra_joule
    fuel = fuel_fraction(raw, raw['horizon_ticks'])
    coal = fuel / power['coal_fuel_joules']
    assert (coal.denominator == 1) is (extra_joule == 0)
    terms = evaluate(raw)['terms']
    assert terms['existing_power_joules_per_tick_upper'] == 2200
    assert terms['planned_power_joules_per_tick_upper'] == 4012
    assert terms['electric_joules_upper'] == (existing + planned) * raw['horizon_ticks'] + power['buffer_capacity_joules_upper']
    assert terms['operating_coal_upper'] == 389 + extra_joule
    assert terms['operating_coal_upper'] == ceil(coal)
    assert terms['bootstrap_fuel_joules_required_forecast'] == ceil(
        fuel_fraction(raw, raw['startup_elapsed_game_ticks_forecast']))


@pytest.mark.parametrize('extra_joule', [0, 1])
def test_bootstrap_fuel_rounds_exact_boundary_and_one_joule_above(extra_joule):
    raw = conversion_example()
    raw['power']['buffer_capacity_joules_upper'] = 1_000_000 + extra_joule
    fuel = fuel_fraction(raw, raw['startup_elapsed_game_ticks_forecast'])
    assert (fuel.denominator == 1) is (extra_joule == 0)
    assert evaluate(raw)['terms']['bootstrap_fuel_joules_required_forecast'] == ceil(fuel)
    assert ceil(fuel) == 98_786_000 + 3 * extra_joule


@pytest.mark.parametrize('limit', ['boiler', 'generators'])
def test_capacity_limits_independently_accept_full_load_and_reject_below(limit):
    raw = conversion_example()
    power = raw['power']
    rate = sum(electric_rate(raw))
    assert rate == 6212
    if limit == 'boiler':
        power['boiler_max_joules_per_tick'] = 2 * rate
        raw['sources'][1]['consumer_max_joules_per_tick'] = 2 * rate
    else:
        power['generator_max_joules_per_tick'] = rate // 2
    at_limit = evaluate(raw)
    assert at_limit['terms']['generation_capacity_joules_per_tick'] == rate
    assert at_limit['eligible'] is True
    if limit == 'boiler':
        power['boiler_max_joules_per_tick'] -= 1
        raw['sources'][1]['consumer_max_joules_per_tick'] -= 1
        expected_capacity = rate - 1
    else:
        power['generator_max_joules_per_tick'] -= 1
        expected_capacity = rate - 2
    below = evaluate(raw)
    assert below['terms']['generation_capacity_joules_per_tick'] == expected_capacity
    assert below['eligible'] is False
    assert below['reason'] == 'insufficient_qualified_generation_capacity'


def test_bootstrap_exact_fuel_threshold_and_one_joule_shortfall():
    raw = conversion_example()
    required = ceil(fuel_fraction(raw, raw['startup_elapsed_game_ticks_forecast']))
    for stored, eligible, reason in [(required, True, 'eligible_conservative_forecast'),
                                     (required - 1, False, 'bootstrap_fuel_shortfall')]:
        raw['power']['boiler_stored_fuel_joules'] = stored
        raw['sources'][1]['consumer_stored_fuel_joules_lower'] = stored
        raw['sources'][1]['consumer_stored_fuel_joules_upper'] = stored
        result = evaluate(raw)
        assert result['terms']['bootstrap_fuel_joules_required_forecast'] == required
        assert result['eligible'] is eligible
        assert result['reason'] == reason


def test_extra_power_cost_does_not_create_manual_credit_or_external_coal():
    raw = conversion_example()
    before = evaluate(raw)['terms']
    raw['power']['drill_max_joules_per_tick'] += 500
    after = evaluate(raw)['terms']
    assert after['operating_coal_upper'] > before['operating_coal_upper']
    assert after['bootstrap_fuel_joules_required_forecast'] > before['bootstrap_fuel_joules_required_forecast']
    assert after['manual_cycles_avoided_forecast'] == before['manual_cycles_avoided_forecast'] == 3
    assert after['manual_actor_ticks_avoided_forecast'] == before['manual_actor_ticks_avoided_forecast'] == 12_000
    assert after['net_external_coal_forecast'] == before['net_external_coal_forecast'] == 30
