from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.planning.decision_support import _paid_service_output_start_evidence
from jev_factorio.planning.service_visits import service_visit
from test_paid_service_input_start import setup as input_case


def output_case(hint, carried=5):
    catalog, state, old, _, _, _ = input_case()
    state.inventory = {'coal': 5, 'copper-plate': 19, 'iron-plate': 40}
    role = 'recipe:copper-plate'
    machine = state.factory['entities'][role]
    machine.update(output={'copper-plate': 1}, fuel={}, input={}, recipe='', crafting=False)
    if hint != 'missing':
        machine['fuel_insertable'] = hint
    else:
        machine.pop('fuel_insertable', None)
    params = {'role': role, 'item': 'copper-plate', 'quantity': 1,
              'receipt': f'{state.tick}:factory_extract:{role}:copper-plate'}
    step = replace(old.steps[0], action='factory_extract', costs={}, parameters=params)
    materials = {k: deepcopy(v) for k, v in old.materials.items()
                 if k not in ('service_visit', 'recipe_input_transfer')}
    materials['output_pickup'] = {
        'item': 'copper-plate', 'observed_output': 1, 'observed_tick': state.tick,
        'planner_item_path': ['automation-science-pack', 'copper-plate'],
        'source_role': role, 'source_unit': machine['unit_number'],
    }
    atomic = replace(old, id='factory:factory_extract:' + role, steps=(step,), materials=materials)
    planner = FactoryPlanner(catalog, state, 'rocket_launch')
    planner.ledger = SimpleNamespace(carried={**state.inventory, 'coal': carried})
    planner.targets = {}
    return state, planner, atomic


@pytest.mark.parametrize(('hint', 'quantity'), [
    ({'coal': 0}, 0), ({'coal': 2}, 2), ({'coal': 10}, 5),
    ('missing', 5), ({}, 5), (None, 5),
    ({'coal': -1}, 0), ({'coal': True}, 0), ({'coal': 1.5}, 0),
    ({'coal': 2**53}, 0), ('bad', 0), ({str(i): 1 for i in range(4097)}, 0),
])
def test_optional_refill_respects_capacity_and_keeps_pickup(hint, quantity):
    state, planner, first = output_case(hint)
    before = deepcopy((state.inventory, state.factory, first))
    visit = service_visit(planner, first)
    assert visit.steps[0] == first.steps[0]
    assert len(visit.steps) == 1 + bool(quantity)
    if quantity:
        refill = visit.steps[1]
        assert refill.action == 'factory_insert'
        assert refill.parameters['role'] == 'recipe:copper-plate'
        assert refill.parameters['item'] == 'coal'
        assert refill.parameters['quantity'] == quantity
        assert refill.costs == {'coal': quantity}
        assert visit.materials['service_visit']['paid_stock_now'] == {'coal': 5}
        assert visit.materials['service_visit']['steps'] == 2
        proof = _paid_service_output_start_evidence(state, planner.catalog, visit)
        assert proof['combined_paid_costs'] == {'coal': quantity}
    else:
        assert visit == first
    assert (state.inventory, state.factory, first) == before


def test_optional_refill_respects_reserved_coal():
    state, planner, first = output_case({'coal': 4}, carried=2)
    before = deepcopy((state.inventory, state.factory))
    visit = service_visit(planner, first)
    assert visit.steps[0] == first.steps[0]
    assert visit.steps[1].parameters['quantity'] == 2
    assert visit.steps[1].costs == {'coal': 2}
    assert visit.materials['service_visit']['paid_stock_now'] == {'coal': 2}
    assert (state.inventory, state.factory) == before
