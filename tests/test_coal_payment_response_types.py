"""The public adapter rejects ambiguous same-RPC payment responses offline."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace

import pytest

from jev_factorio import coal_supply as coal
from jev_factorio.backends.coal_supply import CoalSupplyFactory
from test_coal_native_admission_v1 import _qualified_lua, _run_first_spend


@pytest.fixture(scope='module')
def paid_response():
    lua, bundle = _qualified_lua(target_ore=1500, unit_count=1500)
    envelope, _ = _run_first_spend(lua, bundle)
    assert envelope['admission']['qualified'] is True
    return envelope, {'target': 'recipe:copper-plate',
                      'layout': bundle['recipe:copper-plate']['layout'],
                      'part': 'chest', 'receipt': 'a' * 64}


class NativeDouble:
    def __init__(self, envelope, *, already_paid=False):
        self.envelope = envelope
        self.already_paid = already_paid
        self.calls = []
        self.backend = SimpleNamespace(_fair=SimpleNamespace(approach=self.approach))

    def approach(self, position, name):
        self.calls.append('approach')

    def call(self, name, parameters):
        self.calls.append(name)
        assert name == 'prepare_coal_source'
        return json.dumps({'name': coal.PARTS[parameters['part']],
                           'position': {'x': 1, 'y': 2},
                           'already_paid': self.already_paid})

    def command(self, source):
        self.calls.append('first_payment')
        return json.dumps(self.envelope)


def adapter_for(envelope, *, already_paid=False):
    native = NativeDouble(envelope, already_paid=already_paid)
    epoch = envelope['epoch']
    adapter = CoalSupplyFactory.__new__(CoalSupplyFactory)
    adapter.native = native
    adapter.coal_economic_admission = True
    adapter._last_observation = SimpleNamespace(
        session_id=epoch['session_id'], tick=epoch['tick'],
        factory={'acceptance_runtime': {'actor_unit': epoch['actor_unit']},
                 'coal_supply': {'actor_index': epoch['actor_index'],
                                 'surface_index': epoch['surface_index'],
                                 'force_index': epoch['force_index']}})
    return adapter, native


@pytest.mark.parametrize('path,value', [
    (('attempt', 'paid', 'paid'), True),
    (('attempt', 'paid', 'paid'), 1.0),
    (('attempt', 'paid', 'paid'), 2),
    (('action', 'result', 'placed'), 1),
    (('action', 'result', 'placed'), 1.0),
    (('action', 'result', 'placed'), False),
    (('attempt', 'tick'), 'float'),
    (('attempt', 'tick'), True),
    (('attempt', 'actor_unit'), 'float'),
    (('attempt', 'actor_unit'), True),
    (('attempt', 'admission', 'tick'), 'float'),
    (('attempt', 'admission', 'actor_unit'), 'float'),
    (('attempt', 'admission', 'qualified'), 1),
    (('attempt', 'admission', 'remaining_research_units'), 'float'),
    (('attempt', 'admission', 'whole_construction_kit_carried'), 1),
    (('attempt', 'admission', 'rocket_goal_path'), []),
    (('attempt', 'paid', 'unit_number'), 'float'),
    (('attempt', 'paid', 'tick'), 'float'),
])
def test_ambiguous_payment_response_never_returns_receipt_or_retries(paid_response, path, value):
    original, parameters = paid_response
    response = deepcopy(original)
    parent = response
    for key in path[:-1]:
        parent = parent[key]
    if value == 'float':
        value = float(parent[path[-1]])
    parent[path[-1]] = value
    adapter, native = adapter_for(response)
    with pytest.raises(ValueError):
        adapter.execute(coal.COMMAND, parameters)
    assert native.calls == ['prepare_coal_source', 'approach', 'first_payment']


def test_echoed_nested_bill_requires_same_json_types(paid_response):
    original, parameters = paid_response
    response = deepcopy(original)
    bill = response['attempt']['admission']['research_demand']
    item = next(iter(bill))
    bill[item] = float(bill[item])
    adapter, native = adapter_for(response)
    with pytest.raises(ValueError):
        adapter.execute(coal.COMMAND, parameters)
    assert native.calls == ['prepare_coal_source', 'approach', 'first_payment']


def test_valid_response_returns_receipt(paid_response):
    response, parameters = paid_response
    adapter, native = adapter_for(response)
    receipt = json.loads(adapter.execute(coal.COMMAND, parameters))
    assert receipt['schema'] == 'jev.coal-native-first-payment-receipt.v1'
    assert receipt['attempt'] == response['attempt']
    assert receipt['admission'] == response['admission']
    assert receipt['action'] == response['action']
    assert receipt['response_sha256'] == hashlib.sha256(json.dumps(response).encode()).hexdigest()
    assert native.calls == ['prepare_coal_source', 'approach', 'first_payment']


def test_already_paid_placement_is_inert(paid_response):
    response, parameters = paid_response
    adapter, native = adapter_for(response, already_paid=True)
    assert 'fresh observation' in adapter.execute(coal.COMMAND, parameters)
    assert native.calls == ['prepare_coal_source']
