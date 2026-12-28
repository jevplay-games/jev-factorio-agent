from copy import deepcopy
from functools import lru_cache
import json

import pytest

from test_recipe_transfer_chain import frontier
from jev_factorio.judgments import _qualified_recipe_transfer_chain, question_batch
from jev_factorio.planning.bootstrap_chain import dependency_chain, validate_dependency_chain


@lru_cache(maxsize=1)
def base_frontier():
    return frontier()[:5]


def context():
    snapshot, catalog, plans, rows, state = deepcopy(base_frontier())
    plan = next(p for p in plans if p.id == 'factory:factory_insert:recipe:iron-plate')
    local = plan.materials['local_objective']
    path = plan.materials['recipe_input_transfer']['planner_item_path']
    return snapshot, catalog, plans, rows, state, plan, local, path


@pytest.mark.parametrize('flag,buffered,expected_flight,required', [
    (False, 3, 0, 10),
    (True, 3, 1, 9),
    (None, 3, 0, 10),  # Legacy snapshots can omit the flag.
])
def test_partial_buffer_and_active_batch(flag, buffered, expected_flight, required):
    snapshot, catalog, _, _, state, _, local, path = context()
    machine = snapshot.factory['entities']['recipe:iron-plate']
    machine['input']['iron-ore'] = buffered
    if flag is None:
        machine.pop('crafting', None)
    else:
        machine['crafting'] = flag
    chain = dependency_chain(snapshot, catalog, local, path)
    edge = chain['edges'][-1]
    assert (edge['buffered'], edge['in_flight'], edge['input_inventory_target']) == (
        buffered, expected_flight, required)
    facts = deepcopy(state['facts'])
    facts['factory']['entities']['recipe:iron-plate'] = deepcopy(machine)
    assert validate_dependency_chain(facts, local, path, chain, required)
    assert not validate_dependency_chain(facts, local, path, chain, required + 1)


@pytest.mark.parametrize('flag,buffered', [(False, 13), (True, 12)])
def test_fully_covered_branch_is_not_a_dependency(flag, buffered):
    snapshot, catalog, _, _, state, _, local, path = context()
    witness = dependency_chain(snapshot, catalog, local, path)
    machine = snapshot.factory['entities']['recipe:iron-plate']
    machine['input']['iron-ore'] = buffered
    machine['crafting'] = flag
    with pytest.raises(ValueError, match='already supplied'):
        dependency_chain(snapshot, catalog, local, path)
    facts = deepcopy(state['facts'])
    facts['factory']['entities']['recipe:iron-plate'] = deepcopy(machine)
    assert not validate_dependency_chain(facts, local, path, witness, 13)


@pytest.mark.parametrize('flag', ['true', 'false', '', 0, 1, 0.0, 1.0, None, [], {}])
def test_present_non_boolean_flag_rejected_in_both_paths(flag):
    snapshot, catalog, _, _, state, _, local, path = context()
    machine = snapshot.factory['entities']['recipe:iron-plate']
    machine['crafting'] = False
    witness = dependency_chain(snapshot, catalog, local, path)
    machine['crafting'] = flag
    with pytest.raises(ValueError, match='crafting'):
        dependency_chain(snapshot, catalog, local, path)
    facts = deepcopy(state['facts'])
    facts['factory']['entities']['recipe:iron-plate'] = deepcopy(machine)
    assert not validate_dependency_chain(facts, local, path, witness, 13)


def test_changed_observation_loses_qualified_guidance_and_packet_fits():
    _, _, plans, rows, state, plan, local, path = context()
    proof = rows[plan.id]['recipe_input_transfer_start_evidence']
    witness = proof['recipe_dependency_chain']
    assert validate_dependency_chain(state['facts'], local, path, witness, 13)
    assert _qualified_recipe_transfer_chain(plan, state['facts'], rows[plan.id])
    packet, questions, offered = question_batch(state, plans, max_bytes=48000)
    assert {p.id for p in offered} == {p.id for p in plans}
    assert len(json.dumps({'state': packet, 'questions': questions}, ensure_ascii=False).encode()) <= 48000
    key = plan.id + '/useful_progress'
    assert 'recipe_dependency_chain' in questions[key]['instructions']
    changed = deepcopy(state)
    changed['facts']['factory']['entities']['recipe:iron-plate']['crafting'] = 'false'
    assert not validate_dependency_chain(changed['facts'], local, path, witness, 13)
    assert not _qualified_recipe_transfer_chain(plan, changed['facts'], rows[plan.id])
    _, questions, _ = question_batch(changed, plans, max_bytes=48000)
    assert 'recipe_dependency_chain' not in questions[key]['instructions']


def test_witness_does_not_survive_a_valid_flag_change():
    snapshot, catalog, _, _, state, _, local, path = context()
    machine = snapshot.factory['entities']['recipe:iron-plate']
    machine['crafting'] = False
    witness = dependency_chain(snapshot, catalog, local, path)
    facts = deepcopy(state['facts'])
    facts['factory']['entities']['recipe:iron-plate'] = deepcopy(machine)
    assert validate_dependency_chain(facts, local, path, witness, 13)
    facts['factory']['entities']['recipe:iron-plate']['crafting'] = True
    assert not validate_dependency_chain(facts, local, path, witness, 13)
