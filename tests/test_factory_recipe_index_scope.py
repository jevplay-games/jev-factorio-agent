from copy import deepcopy

import pytest

from jev_factorio.planning.catalog import Catalog
from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.state import GameSnapshot


class CountedRecipes(dict):
    def __init__(self, recipes):
        super().__init__(recipes)
        self.traversals = 0

    def values(self):
        self.traversals += 1
        return super().values()


def recipe(name, ingredient, **extra):
    return {'name': name, 'category': 'crafting', 'enabled': True, 'energy': 1,
            'ingredients': [{'name': ingredient, 'amount': 1, 'type': 'item'}],
            'products': [{'name': name, 'amount': 1, 'type': 'item'}], **extra}


def setup(case='normal'):
    rows = {name: recipe(name, ingredient) for name, ingredient in [
        ('automation-science-pack', 'third'), ('third', 'second'),
        ('second', 'first'), ('first', 'iron-ore')]}
    if case == 'hidden':
        rows['other'] = recipe('other', 'iron-ore', hidden=True,
                               products=[{'name': 'second', 'amount': 1, 'type': 'item'}])
    if case == 'duplicate':
        rows['second']['products'].append(dict(rows['second']['products'][0]))
    if case == 'ambiguous':
        rows['second']['name'] = 'alternative-a'
        rows['other'] = recipe('alternative-b', 'iron-ore',
                               products=[{'name': 'second', 'amount': 1, 'type': 'item'}])
    if case == 'locked':
        rows['second']['enabled'] = False
    recipes = CountedRecipes(rows)
    catalog = Catalog('2.0.77', recipes, {}, {}, {'crafting': True})
    state = GameSnapshot(session_id='test', researched=[], factory={
        'player_connected': True, 'player_bound': True, 'entities': {}, 'produced': {}})
    return catalog, state


class ScanningPlanner(FactoryPlanner):
    def _recipe(self, item, path):
        recipe = self.catalog.recipe_for(item)
        if not recipe['enabled']:
            unlocks = self.catalog.unlocks(recipe['name'])
            if not (set(unlocks) & set(self.researched)):
                if not unlocks:
                    raise ValueError(f"No native technology unlocks {recipe['name']}")
                return recipe, self._research(unlocks[0], path, required_recipe=recipe['name'])
        return recipe, None


def outcome(planner):
    try:
        return planner.plan(), ''
    except (ValueError, KeyError) as error:
        return None, str(error)


@pytest.mark.parametrize('case', ['normal', 'hidden', 'duplicate', 'ambiguous', 'locked'])
def test_complete_plans_and_blockers_match_scanning(case):
    catalog, state = setup(case)
    old_catalog, old_state = deepcopy(catalog), deepcopy(state)
    expected = outcome(ScanningPlanner(old_catalog, old_state, 'automation_science'))
    actual = outcome(FactoryPlanner(catalog, state, 'automation_science'))
    assert actual == expected
    if case in ('normal', 'hidden', 'duplicate'):
        assert actual[0].steps[0].action == 'factory_explore'
        assert catalog.recipes.traversals < old_catalog.recipes.traversals
    else:
        assert actual[1]


def test_rebuild_after_success_and_exception_and_direct_calls():
    catalog, state = setup()
    planner = FactoryPlanner(catalog, state, 'automation_science')
    assert outcome(planner)[0]
    catalog.recipes['second']['hidden'] = True
    assert 'second' in outcome(planner)[1]
    catalog.recipes['second']['hidden'] = False
    assert outcome(planner)[0]
    catalog.recipes['second']['hidden'] = True
    with pytest.raises(ValueError, match='second'):
        planner._recipe('second', ())


def test_no_index_build_for_early_return():
    catalog, state = setup()
    state.factory['player_bound'] = False
    assert outcome(FactoryPlanner(catalog, state, 'automation_science'))[0]
    assert catalog.recipes.traversals == 0


def test_inventory_and_action_gate_remain_live():
    catalog, state = setup()
    state.inventory['iron-ore'] = 10
    planner = FactoryPlanner(catalog, state, 'automation_science')
    baseline = ScanningPlanner(deepcopy(catalog), deepcopy(state), 'automation_science')
    plan, blocker = outcome(planner)
    assert (plan, blocker) == outcome(baseline)
    assert plan.steps[0].action == 'factory_craft'
    # The gate evaluates current inventory, including after a plan was made.
    state.inventory.clear()
    assert not plan.steps[0].allowed(state)
    baseline.snapshot.inventory.clear()
    assert outcome(planner) == outcome(baseline)


def test_research_and_expansion_budget_remain_live():
    catalog, state = setup('locked')
    catalog.technologies['unlock'] = {
        'enabled': True, 'prerequisites': [],
        'effects': [{'type': 'unlock-recipe', 'recipe': 'second'}],
        'trigger': {'type': 'craft-item', 'item': {'name': 'first'}, 'count': 1},
    }
    state.researched = ['unrelated']
    state.factory['produced']['first'] = 1
    baseline = ScanningPlanner(deepcopy(catalog), deepcopy(state), 'automation_science')
    planner = FactoryPlanner(catalog, state, 'automation_science')
    assert outcome(planner) == outcome(baseline)
    planner.researched.append('unlock')
    baseline.researched.append('unlock')
    assert outcome(planner) == outcome(baseline)
    planner.max_expansions = planner.expansions
    baseline.max_expansions = baseline.expansions
    assert outcome(planner) == outcome(baseline)
    assert 'budget exceeded' in outcome(planner)[1]
