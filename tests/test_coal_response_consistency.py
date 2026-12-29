"""The candidate must describe the exact unambiguous native JSON evidence."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json

import pytest

from jev_factorio.coal_economic_v7 import digest
from jev_factorio.planning.coal_admission import evaluate
from test_coal_native_admission_v1 import _goal_projection


def _response(projection, response):
    projection['raw_response'] = response
    projection['response_sha256'] = hashlib.sha256(response.encode('utf-8')).hexdigest()


def _denied_without_side_effects(args):
    before = deepcopy(args)
    result = evaluate(*args)
    assert result['eligible'] is False
    assert result['mutation_authorized'] is False
    assert 'candidate' not in result
    assert 'payment' not in result
    assert args == before


def test_unchanged_qualified_round_trip():
    args = _goal_projection()
    result = evaluate(*args)
    assert result['eligible'] is True
    assert result['mutation_authorized'] is False
    assert result['native_payback_proven'] is False


@pytest.mark.parametrize('field', ['research_demand', 'epoch'])
def test_duplicate_nested_fields_are_rejected_even_with_matching_response_hash(field):
    args = _goal_projection()
    projection = args[3]
    response = projection['raw_response']
    if field == 'research_demand':
        original = '"automation-science-pack":1500'
        duplicate = '"automation-science-pack":1,"automation-science-pack":1500'
    else:
        original = '"actor_index":1'
        duplicate = '"actor_index":2,"actor_index":1'
    assert original in response
    _response(projection, response.replace(original, duplicate, 1))
    _denied_without_side_effects(args)


@pytest.mark.parametrize('representation', ['proof', 'native', 'response'])
@pytest.mark.parametrize('nested', [False, True])
def test_integer_to_float_in_one_admission_representation_is_rejected(representation, nested):
    args = _goal_projection()
    projection = args[3]

    def change(admission):
        values = admission['research_demand'] if nested else admission
        key = 'automation-science-pack' if nested else 'remaining_research_units'
        values[key] = float(values[key])

    if representation == 'proof':
        projection['coal_admission'] = deepcopy(projection['coal_admission'])
        change(projection['coal_admission'])
    elif representation == 'native':
        admission = deepcopy(projection['native'].native_admission)
        change(admission)
        projection['native'] = replace(projection['native'], native_admission=admission)
    else:
        payload = json.loads(projection['raw_response'])
        change(payload['coal_admission'])
        _response(projection, json.dumps(payload, sort_keys=True, separators=(',', ':')))
        projection['native'] = replace(projection['native'], raw_sha256=digest(payload))
    _denied_without_side_effects(args)


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-Infinity', '1e999'])
def test_nonfinite_response_is_rejected(value):
    args = _goal_projection()
    projection = args[3]
    response = projection['raw_response']
    original = '"remaining_research_units":1500'
    assert original in response
    _response(projection, response.replace(original, f'"remaining_research_units":{value}', 1))
    _denied_without_side_effects(args)


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-Infinity', '1e999'])
def test_nonfinite_response_outside_admission_is_rejected(value):
    args = _goal_projection()
    projection = args[3]
    response = projection['raw_response'][:-1] + ',"extra":' + value + '}'
    _response(projection, response)
    _denied_without_side_effects(args)
