"""Projection reuses catalog work only within one evidence packet."""
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest

from jev_factorio.planning.bootstrap_chain import catalog_projection
from jev_factorio.planning.catalog import Catalog


class CountingCatalog(Catalog):
    def recipe_for(self, item):
        self.calls[item] += 1
        return super().recipe_for(item)


def fixture():
    def recipe(name, product, category, ingredient):
        return {'name': name, 'category': category, 'enabled': True,
                'ingredients': [{'name': ingredient, 'amount': 2}],
                'products': [{'name': product, 'amount': 1}]}

    recipes = {
        'alpha': recipe('alpha', 'alpha', 'hand', 'shared'),
        'beta': recipe('beta', 'beta', 'machine', 'shared'),
        'shared': recipe('shared', 'shared', 'machine', 'ore'),
        'source': recipe('source', 'other', 'machine', 'ore'),
    }
    catalog = CountingCatalog('2.0.77', recipes, {}, {'furnace': {'name': 'furnace'}},
                              {'hand': True}, {'ore': 50, 'shared': 100})
    object.__setattr__(catalog, 'calls', Counter())
    snapshot = SimpleNamespace(tick=42, session_id='test-session',
        factory={'entities': {'recipe:source': {'name': 'furnace'}}})
    def plan(id, materials):
        return SimpleNamespace(id=id, materials=materials)
    plans = [
        plan('one', {'buffer_component_demand': {'parent_item_path': ['alpha', 'shared', 'ore']},
                     'output_pickup': {'planner_item_path': ['beta', 'shared', 'ore'],
                                       'source_role': 'recipe:source',
                                       'recipe_dependency_chain': {'recipes': {'shared': 'untrusted'}}}}),
        plan('two', {'buffer_commissioning_demand': {'parent_item_path': ['beta', 'shared', 'ore']},
                     'craft_dependency': {'planner_item_path': ['alpha', 'shared', 'ore'],
                                          'recipe': 'alpha'}}),
    ]
    return snapshot, catalog, plans


def baseline_packet(catalog):
    # The original two loops perform eight lookups in this order, retaining
    # the last detached recipe at each insertion-ordered dictionary key.
    recipes, hand, stacks = {}, {}, {}
    for product in ('alpha', 'shared', 'beta', 'shared', 'beta', 'shared', 'alpha', 'shared'):
        recipe = catalog.recipe_for(product)
        recipes[recipe['name']] = deepcopy(recipe)
        hand[recipe['category']] = bool(catalog.hand_categories.get(recipe['category']))
        if not hand[recipe['category']]:
            for entry in recipe['ingredients']:
                stacks[entry['name']] = catalog.stack_sizes.get(entry['name'], 200)
    # The source recipe is inserted between the first component and path.
    recipes = {
        'alpha': recipes['alpha'], 'shared': recipes['shared'],
        'source': deepcopy(catalog.recipes['source']), 'beta': recipes['beta']}
    return {'schema': 1, 'tick': 42, 'session_id': 'test-session', 'version': catalog.version,
            'recipes': recipes, 'hand_categories': hand, 'stack_sizes': stacks,
            'machines': {'furnace': deepcopy(catalog.machines['furnace'])}}


def test_shared_paths_match_original_packet_with_one_lookup_per_product():
    snapshot, catalog, plans = fixture()
    expected = baseline_packet(catalog)
    assert catalog.calls == Counter({'alpha': 2, 'beta': 2, 'shared': 4})
    catalog.calls.clear()
    packet = catalog_projection(snapshot, catalog, plans)
    assert packet == expected
    assert list(packet['recipes']) == list(expected['recipes'])
    assert catalog.calls == Counter({'alpha': 1, 'beta': 1, 'shared': 1})


def test_projection_is_detached_and_catalog_changes_are_seen_next_call():
    snapshot, catalog, plans = fixture()
    first = catalog_projection(snapshot, catalog, plans)
    first['recipes']['shared']['ingredients'][0]['amount'] = 999
    first['machines']['furnace']['name'] = 'altered'
    assert catalog.recipes['shared']['ingredients'][0]['amount'] == 2
    assert catalog.machines['furnace']['name'] == 'furnace'
    catalog.recipes['shared']['ingredients'][0]['amount'] = 3
    catalog.stack_sizes['ore'] = 25
    catalog.calls.clear()
    second = catalog_projection(snapshot, catalog, plans)
    assert second['recipes']['shared']['ingredients'][0]['amount'] == 3
    assert second['stack_sizes']['ore'] == 25
    assert second['machines']['furnace']['name'] == 'furnace'
    assert catalog.calls == Counter({'alpha': 1, 'beta': 1, 'shared': 1})


def test_recipe_preference_and_ambiguity_are_unchanged():
    snapshot, catalog, plans = fixture()
    alternative = deepcopy(catalog.recipes['shared'])
    alternative['name'] = 'alternative'
    catalog.recipes['alternative'] = alternative
    assert catalog_projection(snapshot, catalog, plans)['recipes']['shared'] == catalog.recipes['shared']
    del catalog.recipes['shared']
    alternative2 = deepcopy(alternative)
    alternative2['name'] = 'alternative2'
    catalog.recipes['alternative2'] = alternative2
    with pytest.raises(ValueError, match='No unambiguous deterministic native recipe for shared'):
        catalog_projection(snapshot, catalog, plans)
