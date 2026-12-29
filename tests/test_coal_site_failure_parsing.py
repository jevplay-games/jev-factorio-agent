"""Historical site parsing must not interrupt grouped fuel failure budgets."""
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio.planning.fuel_failure_budget import acquisition_failures
from test_fuel_service_bounds import direct
from test_grouped_fuel_service import due_scenario


@pytest.mark.parametrize('bad_site', [
    '[' * 1900 + '0' + ']' * 1900,
    '{"name":"coal","surface_index":1,"position":{"x":' + '9' * 400 + ',"y":0}}',
    '{"name":"iron","name":"coal","surface_index":1,"position":{"x":0.5,"y":0.5}}',
    '{"name":"coal","surface_index":2,"surface_index":1,"position":{"x":0.5,"y":0.5}}',
    '{"name":"coal","surface_index":1,"position":{"x":100,"x":0.5,"y":0.5}}',
    '{"name":"coal","surface_index":1,"position":{"x":0.5,"y":0.5},'
    '"position":{"x":0.5,"y":0.5}}',
])
def test_malformed_history_does_not_interrupt_or_inflate_grouped_budget(bad_site):
    state, data = due_scenario()
    plan = direct(state, data)
    assert plan.steps[0].action == 'factory_gather'
    assert plan.materials['fuel_service']['consumer_count'] == 2
    prefix, site = plan.id.split(':site:', 1)
    target_prefix, quantity = prefix.rsplit(':target:', 1)
    assert quantity == '8'

    def site_key(amount, encoded):
        return f'{target_prefix}:target:{amount}:site:{encoded}'

    other_site = json.loads(site)
    other_site['surface_index'] += 1
    failures = {
        site_key(4, site): 1,
        site_key(6, bad_site): 100,
        site_key(7, site): 2,
        site_key(9, json.dumps(other_site)): 100,
        plan.id: 3,
        'factory:factory_gather:coal': 5,
    }
    original = deepcopy(failures)
    assert acquisition_failures(plan, failures) == 6
    assert failures == original
    restored = json.loads(json.dumps(failures))
    assert acquisition_failures(plan, restored) == 6
    assert restored == original

    # The exact plan remains a floor, including when its site is unrecognizable.
    failures[plan.id] = 11
    assert acquisition_failures(plan, failures) == 14
    malformed_plan = replace(plan, id=site_key(6, bad_site))
    assert acquisition_failures(malformed_plan, failures) == 100


def test_decoder_recursion_error_leaves_other_history_available(monkeypatch):
    state, data = due_scenario()
    plan = direct(state, data)
    prefix, site = plan.id.split(':site:', 1)
    target_prefix = prefix.rsplit(':target:', 1)[0]
    deep_site = '[' * 1900 + '0' + ']' * 1900
    deep_key = f'{target_prefix}:target:4:site:{deep_site}'
    failures = {deep_key: 99, plan.id: 2, 'factory:factory_gather:coal': 3}
    decode = json.JSONDecoder.raw_decode

    def limited_decode(decoder, encoded, *args, **kwargs):
        if encoded == deep_site:
            raise RecursionError('decoder nesting limit')
        return decode(decoder, encoded, *args, **kwargs)

    monkeypatch.setattr(json.JSONDecoder, 'raw_decode', limited_decode)
    assert acquisition_failures(plan, failures) == 3
    assert acquisition_failures(replace(plan, id=deep_key), failures) == 99
    assert failures == {deep_key: 99, plan.id: 2, 'factory:factory_gather:coal': 3}
