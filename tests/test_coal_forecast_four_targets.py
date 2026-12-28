"""Four-consumer synthetic forecasts are diagnostic, not native authorization."""
import json

import pytest

from jev_factorio.planning.coal_economic_proof import EconomicInput, validate_proof
from jev_factorio.planning.coal_economics import evaluate
from test_coal_economic_proof import example


def four_targets():
    raw = example()
    furnace, boiler = raw['sources']
    furnace['baseline_coal_demand_forecast'] = 30
    second = {**furnace, 'target_role': 'recipe:iron', 'target_unit': 22,
              'baseline_coal_demand_forecast': 20}
    last = {**furnace, 'target_role': 'workshop', 'target_unit': 23,
            'baseline_coal_demand_forecast': 11}
    boiler['baseline_coal_demand_forecast'] = 30
    boiler['consumer_stored_fuel_joules_lower'] = 200_000_000
    boiler['consumer_stored_fuel_joules_upper'] = 200_000_000
    raw['sources'] = [furnace, second, boiler, last]
    raw['kit'] = {'electric-mining-drill': 4, 'wooden-chest': 4,
                  'inserter': 8, 'transport-belt': 8}
    raw['startup_elapsed_game_ticks_forecast'] = 10_000
    raw['power']['boiler_stored_fuel_joules'] = 200_000_000
    raw['power']['existing_loads'][0]['max_joules_per_tick'] = 6000
    raw['power']['generator_max_joules_per_tick'] = 30_000
    raw['manual_cycle']['actor_ticks'] = 8000
    raw['manual_cycle']['deliveries'] = [
        {'target_role': source['target_role'], 'target_unit': source['target_unit'], 'coal': amount}
        for source, amount in zip(raw['sources'], (4, 3, 2, 5))
    ]
    raw['manual_cycle']['coal_delivered'] = 14
    return raw


def checked_forecast(raw):
    assert EconomicInput.parse(raw).to_dict() == raw
    result = evaluate(raw)
    assert validate_proof(json.loads(json.dumps(result))) == result
    assert result['native_payback_proven'] is False
    assert result['mutation_authorized'] is False
    return result


def test_four_target_forecast_counts_internal_and_complete_manual_cycles():
    result = checked_forecast(four_targets())
    assert result['eligible'] is True
    terms = result['terms']
    branches = terms['branches']
    # 6000 existing + 4*1500 drills + 8*(246+7) inserters.
    # Full horizon and buffer: ceil((14024*100000 + 1000000)/4000000).
    assert terms['operating_coal_upper'] == 351
    assert [row['required_coal_forecast'] for row in branches] == [30, 20, 351, 11]
    assert [row['useful_external_coal_forecast'] for row in branches] == [30, 20, 0, 11]
    assert terms['net_external_coal_forecast'] == 61
    assert terms['total_coal_forecast'] == 412
    assert terms['baseline_manual_coal_demand_forecast'] == 91
    # Per-target whole cycles: 30//4, 20//3, 30//2, 11//5.
    assert terms['manual_cycles_avoided_forecast'] == 2
    assert terms['manual_actor_ticks_avoided_forecast'] == 16_000


def test_last_consumer_below_one_delivery_credits_no_complete_trip():
    raw = four_targets()
    raw['sources'][-1]['baseline_coal_demand_forecast'] = 4
    result = checked_forecast(raw)
    assert result['terms']['manual_cycles_avoided_forecast'] == 0
    assert result['terms']['manual_actor_ticks_avoided_forecast'] == 0
    assert result['eligible'] is False
    assert result['reason'] == 'actor_payback_margin_not_met'


@pytest.mark.parametrize('case', ['reordered', 'missing', 'fifth'])
def test_four_target_input_rejects_unmatched_or_excess_targets(case):
    raw = four_targets()
    if case == 'reordered':
        raw['manual_cycle']['deliveries'][1], raw['manual_cycle']['deliveries'][2] = (
            raw['manual_cycle']['deliveries'][2], raw['manual_cycle']['deliveries'][1])
    elif case == 'missing':
        raw['manual_cycle']['coal_delivered'] -= raw['manual_cycle']['deliveries'].pop()['coal']
    else:
        extra = {**raw['sources'][-1], 'target_role': 'workshop:z', 'target_unit': 24}
        raw['sources'].append(extra)
        raw['manual_cycle']['deliveries'].append(
            {'target_role': extra['target_role'], 'target_unit': extra['target_unit'], 'coal': 1})
        raw['manual_cycle']['coal_delivered'] += 1
        raw['kit'].update({'electric-mining-drill': 5, 'wooden-chest': 5, 'inserter': 10})
    with pytest.raises(ValueError):
        EconomicInput.parse(raw)
    with pytest.raises(ValueError):
        evaluate(raw)


def test_late_branch_cannot_borrow_other_branches_surplus_ore():
    raw = four_targets()
    raw['sources'][-1]['remaining_ore'] = 10
    result = checked_forecast(raw)
    branches = result['terms']['branches']
    assert sum(row['capacity_coal_forecast'] for row in branches) > result['terms']['total_coal_forecast']
    assert branches[-1]['capacity_coal_forecast'] == 10
    assert branches[-1]['required_coal_forecast'] == 11
    assert result['eligible'] is False
    assert result['reason'] == 'source_cannot_cover_bounded_demand_and_power'
