"""A batch wait yields only to currently executable, uncompleted pickups."""
from copy import deepcopy

import pytest

from jev_factorio.bootstrap_output import ROLE as BOOTSTRAP_ROLE
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_factory import machine
from test_ready_work import production_state


def scenario(*, later=True, batching=False, completed=False):
    data, state = production_state(buffered=18)
    entities = state.factory['entities']
    entities[BOOTSTRAP_ROLE] = machine(
        'wooden-chest', unit_number=20, output={'iron-plate': 30},
        position={'x': 100, 'y': 0})
    if batching:
        entities['capacity:iron-plate'] = machine(
            unit_number=21, recipe='iron-plate', output={'iron-plate': 1},
            input={'iron-ore': 18}, crafting=True, fuel={'coal': 10},
            position={'x': 200, 'y': 0})
    if later:
        entities['stock:chest'] = machine(
            'wooden-chest', unit_number=22, output={'iron-plate': 30},
            position={'x': 300, 'y': 0})
        if completed:
            receipt = f'{state.tick}:factory_extract:stock:chest:iron-plate'
            state.factory['receipts'][receipt] = {
                'role': 'stock:chest', 'extracting': True, 'unit_number': 22,
                'item': 'iron-plate', 'quantity': 20}
    return data, state


@pytest.mark.parametrize('batching', [False, True])
def test_skips_unqualified_bootstrap_and_other_batch_wait_for_executable_chest(batching):
    data, state = scenario(batching=batching)
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    forbidden = planner._transfer(BOOTSTRAP_ROLE, 'iron-plate', 20, extracting=True).steps[0]
    assert not forbidden.allowed(state)
    before = deepcopy(state)
    step = planner._need('iron-plate', 20).steps[0]
    assert step.action == 'factory_extract'
    assert step.parameters == {'role': 'stock:chest', 'item': 'iron-plate',
                               'quantity': 20,
                               'receipt': f'{state.tick}:factory_extract:stock:chest:iron-plate'}
    assert step.allowed(state) and not step.satisfied(state)
    assert state == before


@pytest.mark.parametrize('batching,completed', [(False, False), (True, False), (False, True)])
def test_only_rejected_alternatives_preserve_original_wait(batching, completed):
    data, state = scenario(later=completed, batching=batching, completed=completed)
    before = deepcopy(state)
    step = ReadyWorkPlanner(data, state, 'rocket_launch')._need('iron-plate', 20).steps[0]
    assert step.action == 'factory_wait'
    assert step.effect == 'machine_output' and step.threshold == 10
    assert step.verification == {'role': 'recipe:iron-plate'}
    assert state == before
