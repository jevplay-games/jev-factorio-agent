"""Batch waits must not expose output reserved for successor trials."""
from copy import deepcopy

import pytest

from jev_factorio import successors
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from jev_factorio.planning.successors import SuccessorPlanner
from test_factory import machine
from test_successors import GROWTH, SOURCE, flowing_state, native_catalog


def waiting_state():
    state, row = flowing_state()
    state.inventory['iron-plate'] = 0
    state.factory['entities'][SOURCE].update(
        output={'iron-plate': 1}, input={'iron-ore': 18}, crafting=True,
        fuel={'coal': 50}, position={'x': 0, 'y': 0})
    state.factory['entities'][GROWTH]['output'] = {'iron-plate': 30}
    row['trial_collected'] = successors.TRIAL_LIMIT
    return state, row


@pytest.mark.parametrize('private_role', [GROWTH, 'out:chest'])
@pytest.mark.parametrize('include_alias', [False, True])
@pytest.mark.parametrize('public_amount, expected', [(4, 4), (40, 20)])
def test_wait_scan_skips_private_output_and_collects_later_public_stock(
        private_role, public_amount, expected, include_alias):
    state, _ = waiting_state()
    for role in (GROWTH, 'out:chest'):
        state.factory['entities'][role]['output'] = (
            {'iron-plate': 30} if role == private_role else {})
    entities = state.factory['entities']
    if include_alias:
        entities['alias:private'] = deepcopy(entities[private_role])
    entities['z:public'] = machine(
        'wooden-chest', unit_number=99999, output={'iron-plate': public_amount},
        position={'x': 10000, 'y': 10000})
    assert entities['z:public']['unit_number'] not in {
        entities[GROWTH]['unit_number'], entities['out:chest']['unit_number']}
    before = deepcopy(state)
    step = ReadyWorkPlanner(native_catalog(), state, 'rocket_launch')._need('iron-plate', 20).steps[0]
    assert step.action == 'factory_extract'
    assert step.parameters['role'] == 'z:public'
    assert step.parameters['quantity'] == expected
    assert state == before


@pytest.mark.parametrize('private_role', [GROWTH, 'out:chest'])
def test_only_private_stock_retains_predecessor_wait(private_role):
    state, _ = waiting_state()
    for role in (GROWTH, 'out:chest'):
        state.factory['entities'][role]['output'] = (
            {'iron-plate': 30} if role == private_role else {})
    before = deepcopy(state)
    step = ReadyWorkPlanner(native_catalog(), state, 'rocket_launch')._need('iron-plate', 20).steps[0]
    assert step.action == 'factory_wait'
    assert step.effect == 'machine_output' and step.threshold == 10
    assert step.verification['role'] == SOURCE
    assert state == before


def test_successor_planner_retains_bounded_trial_and_exhaustion_falls_back():
    state, row = waiting_state()
    row['trial_collected'] = successors.TRIAL_LIMIT - 3
    before = deepcopy(state)
    plan = SuccessorPlanner(native_catalog(), state, 'rocket_launch')._need('iron-plate', 20)
    step = plan.steps[0]
    assert step.action == 'factory_extract'
    assert step.parameters['role'] == 'out:chest' and step.parameters['quantity'] == 3
    assert plan.materials['successor_supply']['kind'] == 'bounded_trial'
    assert step.allowed(state)
    assert state == before
    row['trial_collected'] = successors.TRIAL_LIMIT
    assert not step.allowed(state)
    fallback = SuccessorPlanner(native_catalog(), state, 'rocket_launch')._need('iron-plate', 20).steps[0]
    assert fallback.action == 'factory_wait' and fallback.verification['role'] == SOURCE


def test_without_successor_extension_unqualified_growth_output_keeps_wait():
    from test_ready_work import production_state

    data, state = production_state(buffered=18)
    state.factory['entities']['growth:iron-plate'] = machine(
        output={'iron-plate': 7}, position={'x': 10000, 'y': 10000})
    state.factory['entities'][SOURCE]['position'] = {'x': 0, 'y': 0}
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    assert not planner._transfer(GROWTH, 'iron-plate', 7, extracting=True).steps[0].allowed(state)
    step = planner._need('iron-plate', 20).steps[0]
    assert step.action == 'factory_wait'
    assert step.verification['role'] == SOURCE
