"""Successor stock stays private across snapshot role aliases."""
from copy import deepcopy

import pytest

from jev_factorio import successors
from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.planning.solid_funding import _acquire_bill
from jev_factorio.planning.successors import SuccessorPlanner
from test_input_route_integration import native_catalog
from test_successors import GROWTH, flowing_state


def aliased_state():
    state, row = flowing_state()
    entities = state.factory['entities']
    entities[GROWTH]['output'] = {'iron-plate': 13}
    entities['aaa:furnace'] = deepcopy(entities[GROWTH])
    entities['aaa:chest'] = deepcopy(entities['out:chest'])
    state.player_position = {'x': 0, 'y': 0}
    return state, row


def test_aliases_cannot_credit_supply_or_generic_pickup():
    state, _ = aliased_state()
    before = deepcopy(state)
    ledger = SupplyLedger.capture(state, native_catalog())
    assert ledger.collectible.get('iron-plate', 0) == 0
    assert ledger.forecast_stock().get('iron-plate', 0) == 0
    assert FactoryPlanner(native_catalog(), state, 'rocket_launch')._output_pickup('iron-plate', 10) is None
    assert state == before


def test_distinct_unit_is_general_supply_and_trial_access_stays_bounded():
    state, row = aliased_state()
    state.factory['entities']['normal:chest'] = deepcopy(state.factory['entities']['out:chest'])
    state.factory['entities']['normal:chest'].update(unit_number=99999, output={'iron-plate': 7})
    before = deepcopy(state)
    assert SupplyLedger.capture(state, native_catalog()).collectible['iron-plate'] == 7
    plan = FactoryPlanner(native_catalog(), state, 'rocket_launch')._output_pickup('iron-plate', 10)
    assert plan.steps[0].parameters['role'] == 'normal:chest'
    row['trial_collected'] = 195
    plan = SuccessorPlanner(native_catalog(), state, 'rocket_launch')._need('iron-plate', 20)
    assert plan.materials['successor_supply']['kind'] == 'bounded_trial'
    assert plan.steps[0].parameters['role'] == 'out:chest'
    assert plan.steps[0].parameters['quantity'] == 5
    row['trial_collected'] = 200
    assert not plan.steps[0].allowed(state)
    before.factory['successors']['sources'][GROWTH]['trial_collected'] = 200
    assert state == before


def test_solid_funding_rejects_private_stock_and_accepts_distinct_stock():
    state, _ = aliased_state()
    state.inventory['iron-plate'] = 0
    before = deepcopy(state)
    with pytest.raises(ValueError):
        _acquire_bill({'iron-plate': 5}, 'test:kit', state, native_catalog())
    assert state == before
    state.factory['entities']['normal:chest'] = deepcopy(state.factory['entities']['out:chest'])
    state.factory['entities']['normal:chest'].update(unit_number=99999, output={'iron-plate': 7})
    plan, _, collected = _acquire_bill({'iron-plate': 5}, 'test:kit', state, native_catalog())
    assert plan.steps[0].parameters['role'] == 'normal:chest'
    assert collected[('normal:chest', 'iron-plate')] == 5


@pytest.mark.parametrize('identity', [None, True, False, 0, -1, '17', 17.0])
def test_invalid_unit_identities_do_not_make_unrelated_roles_private(identity):
    state, _ = flowing_state()
    state.factory['entities'][GROWTH]['unit_number'] = identity
    state.factory['entities']['ordinary'] = {'unit_number': identity}
    assert successors.private_output(GROWTH, state)
    assert successors.private_output('out:chest', state)
    assert not successors.private_output('ordinary', state)


def test_missing_units_and_absent_role_do_not_match():
    state, _ = flowing_state()
    state.factory['entities'][GROWTH].pop('unit_number')
    state.factory['entities']['ordinary'] = {}
    assert not successors.private_output('ordinary', state)
    assert not successors.private_output('missing', state)


@pytest.mark.parametrize('private,ordinary', [(1, True), (True, 1), (0, False), (False, 0)])
@pytest.mark.parametrize('private_role', [GROWTH, 'out:chest'])
def test_boolean_identities_never_alias_integers(private, ordinary, private_role):
    state, _ = flowing_state()
    state.factory['entities'][private_role]['unit_number'] = private
    state.factory['entities']['ordinary'] = {'unit_number': ordinary}
    assert not successors.private_output('ordinary', state)
