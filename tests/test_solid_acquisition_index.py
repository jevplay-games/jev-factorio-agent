"""Evidence equivalence and decision-local recipe indexing."""
from types import SimpleNamespace

import pytest

from jev_factorio.planning.catalog import Catalog
from jev_factorio.planning.solid_funding import acquisition_evidence, digest
from jev_factorio.planning.solid_investment import PACKS, RECIPES


def recipe(name, ingredients=(), products=None, **extra):
    return {'name': name, 'category': 'crafting', 'enabled': True,
            'ingredients': [{'name': n, 'amount': 1} for n in ingredients],
            'products': products if products is not None else [{'name': name, 'amount': 1}],
            **extra}


def catalog(recipes):
    return Catalog('2.0.1', {r['name']: r for r in recipes}, {
        'locked-tech': {'effects': [{'type': 'unlock-recipe', 'recipe': 'inserter'}]},
        'science-tech': {'effects': [], 'count': 10,
                         'ingredients': [{'name': 'automation-science-pack', 'amount': 1}]},
        'irrelevant': {'effects': [], 'ingredients': [{'name': 'other', 'amount': 1}]},
    }, {}, {'crafting': True}, {'iron-plate': 100})


def scan_reference(row, cat, reserved):
    def closure(roots):
        names, visited, pending = set(), set(), list(sorted(roots))
        while pending:
            item = pending.pop()
            if item in visited:
                continue
            visited.add(item)
            if len(visited) > 512:
                raise ValueError('Admission recipe evidence exceeds bound')
            try:
                found = cat.recipe_for(item)
            except ValueError:
                continue
            names.add(found['name'])
            pending.extend(value['name'] for value in found.get('ingredients', []))
        return names

    kit_names = closure({'inserter', 'transport-belt'})
    names = kit_names | closure(RECIPES)
    kit = {'recipes': {name: cat.recipes[name] for name in sorted(kit_names)},
           'hand_categories': cat.hand_categories, 'version': cat.version}
    technologies = {}
    for name, value in cat.technologies.items():
        effects = [effect for effect in value.get('effects', [])
                   if effect.get('type') == 'unlock-recipe' and effect.get('recipe') in names]
        ingredients = value.get('ingredients', [])
        supported = (isinstance(ingredients, list) and 1 <= len(ingredients) <= 8
                     and all(isinstance(item, dict) and item.get('name') in PACKS for item in ingredients))
        if supported or effects:
            technologies[name] = {'effects': effects}
            if supported:
                technologies[name].update({key: value[key] for key in ('count', 'ingredients', 'trigger') if key in value})
    return {'catalog': kit, 'reserved': reserved, 'technologies': technologies,
            'recipes': {name: cat.recipes[name] for name in sorted(names - set(kit['recipes']))},
            'stack_sizes': {row['item']: cat.stack_sizes.get(row['item'], 20)}}


def compare(cat):
    row, reserved = {'item': 'iron-plate'}, {'iron-plate': 7}
    expected = scan_reference(row, cat, reserved)
    actual = acquisition_evidence(row, SimpleNamespace(), cat, reserved)
    assert actual == expected
    assert digest(actual) == digest(expected)
    return actual


def test_reference_shared_locked_alternatives_and_cycles():
    cat = catalog([
        recipe('inserter', ['shared', 'ambiguous', 'cycle-a'], enabled=False),
        recipe('transport-belt', ['shared', 'iron-ore']),
        recipe('automation-science-pack', ['shared', 'petroleum-gas', 'hidden-only']),
        recipe('shared', ['iron-ore']),
        recipe('cycle-a', ['cycle-b']), recipe('cycle-b', ['cycle-a']),
        recipe('alt-one', products=[{'name': 'ambiguous', 'amount': 1}]),
        recipe('alt-two', products=[{'name': 'ambiguous', 'amount': 1}]),
        recipe('other-oil', products=[{'name': 'petroleum-gas', 'amount': 1}]),
        recipe('basic-oil-processing', products=[{'name': 'petroleum-gas', 'amount': 1},
                                                  {'name': 'petroleum-gas', 'amount': 1}]),
        recipe('hidden', products=[{'name': 'hidden-only', 'amount': 1}], hidden=True),
        recipe('random', products=[{'name': 'iron-ore', 'amount': 1, 'probability': 0.5}]),
        recipe('zero', products=[{'name': 'iron-ore', 'amount': 0}]),
    ])
    evidence = compare(cat)
    assert set(evidence['catalog']['recipes']) == {'inserter', 'transport-belt', 'shared', 'cycle-a', 'cycle-b'}
    assert set(evidence['recipes']) == {'automation-science-pack', 'basic-oil-processing'}
    assert set(evidence['technologies']) == {'locked-tech', 'science-tech'}
    assert evidence['reserved'] == {'iron-plate': 7}


class CountingRecipes(dict):
    def __init__(self, *args):
        super().__init__(*args)
        self.scans = 0

    def values(self):
        self.scans += 1
        return super().values()


@pytest.mark.parametrize('length', [3, 150])
def test_recipe_scans_are_constant(length):
    chain = [recipe(f'node-{i}', [f'node-{i+1}'] if i + 1 < length else ['raw'])
             for i in range(length)]
    cat = catalog([recipe('inserter', ['node-0']), recipe('transport-belt', ['node-0']),
                   recipe('automation-science-pack', ['node-0']), *chain,
                   *(recipe(f'unused-{i}') for i in range(1200))])
    object.__setattr__(cat, 'recipes', CountingRecipes(cat.recipes))
    expected = scan_reference({'item': 'iron-plate'}, cat, {})
    assert cat.recipes.scans > length
    cat.recipes.scans = 0
    actual = acquisition_evidence({'item': 'iron-plate'}, None, cat, {})
    assert actual == expected and digest(actual) == digest(expected)
    assert cat.recipes.scans == 1


def test_catalog_mutations_visible_next_call():
    cat = catalog([recipe('inserter', ['ore']), recipe('transport-belt', ['ore'])])
    before = digest(compare(cat))
    cat.recipes['ore'] = recipe('ore', ['new-raw'])
    cat.recipes['inserter']['ingredients'].append({'name': 'new-part', 'amount': 1})
    cat.recipes['new-part'] = recipe('new-part')
    after = compare(cat)
    assert before != digest(after)
    assert {'ore', 'new-part'} <= set(after['catalog']['recipes'])


def test_independent_traversal_limits():
    # Both closures visit over half the limit but each remains below it.
    chain = [recipe(f'n{i}', [f'n{i+1}'] if i < 299 else []) for i in range(300)]
    cat = catalog([recipe('inserter', ['n0']), recipe('automation-science-pack', ['n0']), *chain])
    compare(cat)
    cat.recipes['n299']['ingredients'] = [{'name': f'extra{i}', 'amount': 1} for i in range(220)]
    with pytest.raises(ValueError, match='exceeds bound'):
        scan_reference({'item': 'iron-plate'}, cat, {})
    with pytest.raises(ValueError, match='exceeds bound'):
        acquisition_evidence({'item': 'iron-plate'}, None, cat, {})
