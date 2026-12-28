"""Only planner-shaped target quantities contribute to site failure budgets."""
import json
from copy import deepcopy
from dataclasses import replace

from jev_factorio.planning.fuel_failure_budget import acquisition_failures
from test_fuel_service_bounds import direct
from test_grouped_fuel_service import due_scenario


def test_grouped_site_counts_canonical_targets_through_json_round_trip():
    state, data = due_scenario()
    plan = direct(state, data)
    assert plan.steps[0].action == 'factory_gather'
    assert plan.materials['fuel_service']['consumer_count'] == 2
    prefix, site = plan.id.split(':site:', 1)
    target_prefix, quantity = prefix.rsplit(':target:', 1)
    assert quantity == '8'

    def key(amount, suffix='', wrapper=''):
        return f'{wrapper}{target_prefix}:target:{amount}:site:{site}{suffix}'

    other_site = json.loads(site)
    other_site['surface_index'] += 1
    other_key = f'{target_prefix}:target:5:site:{json.dumps(other_site)}'
    failures = {
        plan.id: 1,
        key('4'): 2,
        key('12', wrapper='outer:'): 3,
        key('9', ':remainder-quantity:2'): 4,
        key('1' + '0' * 1000): 5,
        other_key: 60,
        **{key(amount): 100 for amount in ('0', '00', '04', '²', '١', '1²', '１')},
        key('6', ':remainder-quantity:0'): 100,
        key('7', ':remainder-quantity:01'): 100,
        key('10', ':unexpected'): 100,
    }
    original = deepcopy(failures)
    other = replace(plan, id=other_key)
    for history in (failures, json.loads(json.dumps(failures))):
        assert acquisition_failures(plan, history) == 15
        assert acquisition_failures(other, history) == 60
        assert history == original


def test_exact_floor_legacy_floor_and_remainder_plan_are_preserved():
    state, data = due_scenario()
    plan = direct(state, data)
    prefix, site = plan.id.split(':site:', 1)
    malformed = replace(plan, id=prefix.rsplit(':target:', 1)[0] + ':target:00:site:' + site)
    remainder = replace(plan, id=plan.id + ':remainder-quantity:1')
    failures = {plan.id: 2, malformed.id: 19, 'factory:factory_gather:coal': 7}
    assert acquisition_failures(plan, failures) == 7
    assert acquisition_failures(malformed, failures) == 19
    assert acquisition_failures(remainder, failures) == 0
    failures[remainder.id] = 3
    assert acquisition_failures(remainder, failures) == 3
