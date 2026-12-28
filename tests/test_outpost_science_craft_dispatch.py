"""Offline paid science craft through the composed outpost controller."""
from copy import deepcopy
import json

import pytest

from test_outpost_maintenance_progress import composed, _retain_outposts


RECIPE = 'logistic-science-pack'


def setup_craft(tmp_path, fuel):
    loop, backend = composed(tmp_path, packs=0, coal=0, fuel=fuel)
    _retain_outposts(loop, backend.state)
    loop.memory.input_commitments = {
        source: {key: deepcopy(row[key]) for key in ('layout', 'source_unit', 'parts')}
        for source, row in backend.state.factory['input_routes']['sources'].items()}
    loop.memory.failures['retained-attempt'] = 2
    return loop, backend


def install_craft_double(loop, backend, checkpoint):
    data = backend.enable_factory()

    def execute(action, args):
        saved = json.loads(checkpoint.read_text())
        assert saved['pending']['dispatch'] == 'prepared'
        assert saved['pending']['action'] == action == 'factory_craft'
        assert saved['active_plan']['steps'][saved['step_index']]['parameters'] == args
        assert saved['outpost_commitments'] == loop.memory.outpost_commitments
        assert saved['failures']['retained-attempt'] == 2
        assert args['recipe'] == RECIPE
        backend.calls.append((action, deepcopy(args)))
        recipe = data.recipes[args['recipe']]
        for ingredient in recipe['ingredients']:
            amount = ingredient['amount'] * args['batches']
            assert backend.state.inventory.get(ingredient['name'], 0) >= amount
            backend.state.inventory[ingredient['name']] -= amount
        for product in recipe['products']:
            item = product['name']
            backend.state.inventory[item] = backend.state.inventory.get(item, 0) + product['amount'] * args['batches']
        return 'synthetic paid craft; verify through observation'

    backend.execute = execute


@pytest.mark.parametrize('fuel', [0, 2])
def test_paid_science_craft_prepared_and_verified_without_coal_trip(tmp_path, fuel):
    loop, backend = setup_craft(tmp_path, fuel)
    install_craft_double(loop, backend, tmp_path / 'state.json')
    before = deepcopy(backend.state.inventory)
    ownership = deepcopy((loop.memory.input_commitments, loop.memory.output_commitments,
                          loop.memory.outpost_commitments))
    recipe = backend.enable_factory().recipes[RECIPE]
    assert recipe['ingredients'] == [{'name': 'transport-belt', 'amount': 1, 'type': 'item'}]
    result = loop.step()
    assert result['verified'], result
    assert len(backend.calls) == 1
    action, args = backend.calls[0]
    assert action == 'factory_craft' and args['recipe'] == RECIPE
    assert backend.state.inventory['transport-belt'] == before['transport-belt'] - args['batches']
    assert backend.state.inventory[RECIPE] == args['batches']
    assert backend.state.inventory['coal'] == 0
    assert loop.memory.pending is None
    assert loop.memory.failures['retained-attempt'] == 2
    assert (loop.memory.input_commitments, loop.memory.output_commitments,
            loop.memory.outpost_commitments) == ownership


def test_withdrawn_ingredient_rejected_before_fresh_admission(tmp_path):
    loop, backend = setup_craft(tmp_path, 0)
    install_craft_double(loop, backend, tmp_path / 'state.json')
    ownership = deepcopy((loop.memory.input_commitments, loop.memory.output_commitments,
                          loop.memory.outpost_commitments))
    before = deepcopy(backend.state.inventory)
    observe = backend.observe
    withdrawn = []

    def observe_with_withdrawal():
        # The plan has been chosen and saved, but has not reached dispatch.
        if loop.memory.active_plan is not None and not withdrawn:
            step = loop.memory.active_plan['steps'][0]
            assert step['action'] == 'factory_craft' and step['parameters']['recipe'] == RECIPE
            withdrawn.append(backend.state.inventory['transport-belt'])
            backend.state.inventory['transport-belt'] = 0
        return observe()

    backend.observe = observe_with_withdrawal
    result = loop.step()
    assert withdrawn and withdrawn[0] > 0
    assert not result['verified'], result
    assert backend.calls == []
    before['transport-belt'] = 0
    assert backend.state.inventory == before
    assert backend.state.inventory[RECIPE] == 0
    assert backend.state.inventory['coal'] == 0
    assert loop.memory.pending is None
    assert loop.memory.failures['retained-attempt'] == 2
    assert (loop.memory.input_commitments, loop.memory.output_commitments,
            loop.memory.outpost_commitments) == ownership
