"""A native unit cannot contribute facts from incompatible observations."""
from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.ready_work import compile_ready_factory
from test_demand_service import science_state
from test_factory import machine, recipe


def observations():
    state, data = science_state()
    data.recipes['other'] = recipe('other', {'iron-ore': 1})
    state.inventory = {'coal': 7}
    entity = machine(unit_number=22, recipe='iron-plate', input={'iron-ore': 4},
                     output={'iron-plate': 3}, crafting=True)
    return state, data, entity


@pytest.mark.parametrize('field,value', [
    ('recipe', 'other'),
    ('input', {'iron-ore': 6}),
    ('input', {'copper-ore': 4}),
    ('output', {'iron-plate': 5}),
    ('output', {'copper-plate': 3}),
    ('crafting', False),
])
@pytest.mark.parametrize('reverse', [False, True])
def test_conflicting_aliases_rejected_by_ledger_and_planner(field, value, reverse):
    state, data, entity = observations()
    other = deepcopy(entity)
    other[field] = value
    state.factory['entities'] = dict(zip(('a', 'z'),
                                         (other, entity) if reverse else (entity, other)))
    before = deepcopy(state)
    with pytest.raises(ValueError, match='alias'):
        SupplyLedger.capture(state, data)
    plans, reason = compile_ready_factory('rocket_launch', state, data)
    assert not plans and 'alias' in reason
    assert state == before


def test_identical_aliases_are_counted_once_despite_unrelated_metadata():
    state, data, entity = observations()
    other = deepcopy(entity)
    other.update(position={'x': 4, 'y': 9}, fuel={'coal': 50}, energy=42)
    state.factory['entities'] = {'a': entity, 'z': other}
    ledger = SupplyLedger.capture(state, data, reserved={'coal': 2})
    assert ledger.carried == {'coal': 5}
    assert ledger.machine_inputs == {'iron-ore': 4}
    assert ledger.collectible == {'iron-plate': 3}
    assert ledger.queued_output == {'iron-plate': 4}
    assert ledger.in_flight_output == {'iron-plate': 1}
    assert ledger.forecast_stock() == {'coal': 5, 'iron-plate': 8}


def test_distinct_units_can_have_different_facts():
    state, data, entity = observations()
    other = deepcopy(entity)
    other.update(unit_number=23, recipe='other', input={'iron-ore': 2},
                 output={'other': 1}, crafting=False)
    state.factory['entities'] = {'a': entity, 'z': other}
    ledger = SupplyLedger.capture(state, data)
    assert ledger.carried == {'coal': 7}
    assert ledger.machine_inputs == {'iron-ore': 6}
    assert ledger.forecast_stock() == {'coal': 7, 'iron-plate': 8, 'other': 3}


def test_private_alias_is_excluded_before_comparison(monkeypatch):
    state, data, entity = observations()
    other = deepcopy(entity)
    other['output'] = {'iron-plate': 99}
    state.factory['entities'] = {'a': entity, 'z': other}
    monkeypatch.setattr('jev_factorio.coal_supply.private_source_roles', lambda snapshot: {'z'})
    ledger = SupplyLedger.capture(state, data)
    assert ledger.carried == {'coal': 7}
    assert ledger.forecast_stock() == {'coal': 7, 'iron-plate': 8}


def test_capital_frontier_preserves_alias_blocker_during_research():
    from types import SimpleNamespace

    from jev_factorio.controller import HierarchicalLoop
    from jev_factorio.memory import CampaignMemory

    state, data, entity = observations()
    state.factory['entities'].update(a=entity, z=dict(entity, output={'iron-plate': 2}))
    loop = HierarchicalLoop(SimpleNamespace(), policy='deterministic', target='rocket_launch',
                            factory_scheduling='ready-work')
    loop.catalog = data
    loop.memory = CampaignMemory(state.session_id, loop.target, active_goal=loop.target)
    plans, reason = loop._work_candidates(state)
    assert not plans and 'alias' in reason


@pytest.mark.parametrize('field', ['input', 'output'])
@pytest.mark.parametrize('amount', [2**53 + 1, 10**1000])
def test_alias_evidence_rejects_unrepresentable_quantities(field, amount):
    state, data, entity = observations()
    entity[field] = {'iron-ore': amount}
    state.factory['entities'] = {'a': entity, 'z': deepcopy(entity)}
    message = 'Invalid quantity' if amount == 10**1000 else 'Unrepresentable material quantity'
    with pytest.raises(ValueError, match=message):
        SupplyLedger.capture(state, data)
