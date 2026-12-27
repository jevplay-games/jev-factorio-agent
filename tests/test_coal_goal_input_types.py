"""Reject malformed current evidence without granting coal authority."""
from dataclasses import replace
from copy import deepcopy

import pytest

from jev_factorio.planning.coal_goal_alignment import evaluate
from test_coal_goal_alignment import case
from test_factory import recipe


def denied(args):
    before = deepcopy(args)
    result = evaluate(*args)
    assert result['relevant'] is False
    assert result['future_commitment'] is False
    assert result['mutation_authorized'] is False
    assert args == before


@pytest.mark.parametrize('field', ['player_index', 'surface_index', 'force_index', 'actor_unit'])
def test_boolean_runtime_identifiers_do_not_equal_one(field):
    snapshot, memory, catalog, native = case()
    runtime = snapshot.factory['acceptance_runtime']
    runtime[field] = True
    if field == 'actor_unit':
        native = replace(native, actor_unit=1)
    else:
        key = {'player_index': 'actor_index', 'surface_index': 'surface_index',
               'force_index': 'force_index'}[field]
        native = replace(native, epoch=replace(native.epoch, **{key: 1}))
    denied((snapshot, memory, catalog, native))


@pytest.mark.parametrize('field', ['actor_index', 'surface_index', 'force_index'])
def test_boolean_native_identifiers_do_not_equal_one(field):
    snapshot, memory, catalog, native = case()
    key = 'player_index' if field == 'actor_index' else field
    snapshot.factory['acceptance_runtime'][key] = 1
    native = replace(native, epoch=replace(native.epoch, **{field: True}))
    denied((snapshot, memory, catalog, native))


def test_boolean_native_actor_unit_does_not_equal_one():
    snapshot, memory, catalog, native = case()
    snapshot.factory['acceptance_runtime']['actor_unit'] = 1
    denied((snapshot, memory, catalog, replace(native, actor_unit=True)))


@pytest.mark.parametrize('field', ['snapshot', 'memory', 'runtime', 'native'])
def test_invalid_equal_session_identifiers(field):
    snapshot, memory, catalog, native = case()
    snapshot.session_id = memory.session_id = 'session'
    snapshot.factory['acceptance_runtime']['session_id'] = 'session'
    native = replace(native, epoch=replace(native.epoch, session_id='session'))
    if field == 'snapshot': snapshot.session_id = 1
    elif field == 'memory': memory.session_id = 1
    elif field == 'runtime': snapshot.factory['acceptance_runtime']['session_id'] = 1
    else: native = replace(native, epoch=replace(native.epoch, session_id=1))
    denied((snapshot, memory, catalog, native))


@pytest.mark.parametrize('field', ['snapshot', 'memory', 'runtime', 'native'])
def test_equal_boolean_ticks_are_not_valid(field):
    snapshot, memory, catalog, native = case()
    snapshot.tick = memory.last_tick = 1
    snapshot.factory['acceptance_runtime']['tick'] = 1
    native = replace(native, epoch=replace(native.epoch, tick=1))
    if field == 'snapshot': snapshot.tick = True
    elif field == 'memory': memory.last_tick = True
    elif field == 'runtime': snapshot.factory['acceptance_runtime']['tick'] = True
    else: native = replace(native, epoch=replace(native.epoch, tick=True))
    denied((snapshot, memory, catalog, native))


@pytest.mark.parametrize('history', [None, '', [None], [''], [True], ['other', 'other']])
def test_malformed_research_history(history):
    args = case()
    args[0].researched = history
    denied(args)


@pytest.mark.parametrize('bill', [[], [{'name': '', 'amount': 1}],
    [{'name': 'automation-science-pack', 'amount': True}],
    [{'name': 'automation-science-pack', 'amount': 1.0}],
    [{'name': 'automation-science-pack', 'amount': 0}],
    [{'name': 'automation-science-pack', 'amount': -1}],
    [{'name': 'automation-science-pack', 'amount': 1},
     {'name': 'automation-science-pack', 'amount': 1}]])
def test_invalid_catalog_bill(bill):
    args = case()
    args[2].technologies['current-study']['ingredients'] = bill
    # Even equal malformed native evidence must not turn a malformed bill into proof.
    native_bill = tuple((row['name'], row['amount']) for row in bill)
    native = replace(args[3], research_work=replace(args[3].research_work, ingredients=native_bill))
    denied((*args[:3], native))


@pytest.mark.parametrize('ingredients', [(), (('', 1),), (('automation-science-pack', True),),
    (('automation-science-pack', 1.0),), (('automation-science-pack', 0),),
    (('automation-science-pack', 1), ('automation-science-pack', 1))])
def test_invalid_decoded_bill(ingredients):
    args = case()
    native = replace(args[3], research_work=replace(args[3].research_work, ingredients=ingredients))
    denied((*args[:3], native))


def test_valid_bills_and_later_native_tick_remain_relevant():
    for typed in (False, True):
        snapshot, memory, catalog, native = case()
        if typed:
            catalog.technologies['current-study']['ingredients'][0]['type'] = 'item'
        native = replace(native, epoch=replace(native.epoch, tick=snapshot.tick + 1))
        result = evaluate(snapshot, memory, catalog, native)
        assert result['relevant'] is True
        assert result['future_commitment'] is False
        assert result['mutation_authorized'] is False


@pytest.mark.parametrize('route', ['rocket', 'assembler'])
def test_valid_goal_paths_with_distinct_pack_bill(route):
    snapshot, memory, catalog, native = case()
    catalog.technologies['current-study']['ingredients'].append(
        {'name': 'logistic-science-pack', 'amount': 2, 'type': 'item'})
    native = replace(native, research_work=replace(native.research_work, ingredients=(
        ('automation-science-pack', 1), ('logistic-science-pack', 2))))
    if route == 'assembler':
        catalog.technologies['rocket-silo']['prerequisites'] = []
        catalog.recipes['assembling-machine-1'] = recipe(
            'assembling-machine-1', {'iron-plate': 5}, enabled=False)
        catalog.machines['assembling-machine-1'] = {'categories': {'crafting': True}}
        catalog.technologies['current-study']['effects'] = [
            {'type': 'unlock-recipe', 'recipe': 'assembling-machine-1'}]
    args = (snapshot, memory, catalog, native)
    before = deepcopy(args)
    result = evaluate(*args)
    assert result['relevant'] is True
    assert result['reason'] == ('rocket_silo_prerequisite' if route == 'rocket'
                                else 'assembler_capability_prerequisite')
    assert result['future_commitment'] is False
    assert result['mutation_authorized'] is False
    assert args == before
