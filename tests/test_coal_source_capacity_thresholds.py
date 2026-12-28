"""Exact synthetic branch capacity cutoffs, not native payback evidence."""
import json
from copy import deepcopy

import pytest

from jev_factorio.planning.coal_economic_proof import validate_proof
from jev_factorio.planning.coal_economics import evaluate
from test_coal_economic_proof import example


def discounted_production(raw, source):
    # Independent integer calculation: 75% utilization over post-startup ticks.
    active = raw['horizon_ticks'] - raw['startup_elapsed_game_ticks_forecast']
    return active * source['mining_speed_ppm'] * 3 // (source['ore_mining_ticks'] * 1_000_000 * 4)


def assert_result(raw, selected, capacity, required, eligible, baseline):
    original = deepcopy(raw)
    result = evaluate(raw)
    assert raw == original
    assert result['eligible'] is eligible
    assert result['reason'] == ('eligible_conservative_forecast' if eligible else
                                'source_cannot_cover_bounded_demand_and_power')
    assert result['mutation_authorized'] is False
    assert result['native_payback_proven'] is False
    assert validate_proof(json.loads(json.dumps(result))) == result
    terms = result['terms']
    assert terms['active_ticks_forecast'] == 93_800
    assert terms['operating_coal_upper'] == 126
    assert terms['net_external_coal_forecast'] == 30
    assert terms['total_coal_forecast'] == 156
    assert terms['manual_cycles_avoided_forecast'] == 3
    assert terms['manual_actor_ticks_avoided_forecast'] == 12_000
    for key in ('operating_coal_upper', 'electric_joules_upper', 'material_opportunity_points',
                'total_actor_cost_ticks_forecast', 'manual_cycles_avoided_forecast',
                'manual_actor_ticks_avoided_forecast'):
        assert terms[key] == baseline['terms'][key]
    for index, branch in enumerate(terms['branches']):
        source = raw['sources'][index]
        expected_required = 30 if index == 0 else 126
        expected_capacity = min(source['remaining_ore'], discounted_production(raw, source))
        assert branch == {
            'target_role': source['target_role'], 'target_unit': source['target_unit'],
            'capacity_coal_forecast': expected_capacity,
            'required_coal_forecast': expected_required,
            'useful_external_coal_forecast': 30 if index == 0 else 0,
            'baseline_coal_demand_forecast': 30 if index == 0 else 10,
            'additional_demand_coal_ceiling': 38 if index == 0 else 15,
            'demand_basis': source['demand_basis'],
        }
    assert terms['branches'][selected]['capacity_coal_forecast'] == capacity
    assert terms['branches'][selected]['required_coal_forecast'] == required
    other = terms['branches'][1 - selected]
    assert other['capacity_coal_forecast'] > other['required_coal_forecast'] + 1
    return result


@pytest.mark.parametrize('selected,required', [(0, 30), (1, 126)], ids=['furnace', 'boiler'])
@pytest.mark.parametrize('shortfall', [0, 1], ids=['exact-ore', 'one-ore-short'])
def test_remaining_ore_cutoff_is_per_branch(selected, required, shortfall):
    raw = example()
    baseline = evaluate(raw)
    source = raw['sources'][selected]
    assert discounted_production(raw, source) > required
    source['remaining_ore'] = required - shortfall
    assert_result(raw, selected, required - shortfall, required, shortfall == 0, baseline)


@pytest.mark.parametrize('selected,required', [(0, 30), (1, 126)], ids=['furnace', 'boiler'])
@pytest.mark.parametrize('shortfall', [0, 1], ids=['exact-speed', 'one-speed-unit-short'])
def test_mining_speed_cutoff_is_per_branch(selected, required, shortfall):
    raw = example()
    baseline = evaluate(raw)
    source = raw['sources'][selected]
    active = raw['horizon_ticks'] - raw['startup_elapsed_game_ticks_forecast']
    assert raw['startup_elapsed_game_ticks_forecast'] > 0
    numerator = required * source['ore_mining_ticks'] * 1_000_000 * 4
    denominator = active * 3
    minimum_speed = (numerator + denominator - 1) // denominator
    source['mining_speed_ppm'] = minimum_speed - shortfall
    forecast = discounted_production(raw, source)
    assert forecast == required - shortfall
    assert source['remaining_ore'] > required
    assert_result(raw, selected, forecast, required, shortfall == 0, baseline)
