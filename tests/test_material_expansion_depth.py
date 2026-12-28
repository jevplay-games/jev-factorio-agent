from __future__ import annotations

import dataclasses
import importlib.util
from pathlib import Path
import sys

import pytest

from jev_factorio.planning.materials import Recipe, requirements


def chain(depth, cycle=False):
    return [Recipe(f'r{i}', {f'i{i + 1}' if i + 1 < depth else ('i0' if cycle else 'ore'): 1},
                   {f'i{i}': 1}) for i in range(depth)]


def test_chain_deeper_than_interpreter_limit():
    depth = sys.getrecursionlimit() + 100
    with pytest.raises(ValueError, match='^Material expansion budget exceeded$'):
        requirements({'i0': 1}, {}, chain(depth))
    plan = requirements({'i0': 1}, {}, chain(depth), max_expansions=depth + 1)
    assert len(plan.batches) == depth
    assert plan.shortages == {'ore': 1}


def test_exact_expansion_budget_includes_shortages_and_not_stock():
    recipes = chain(12)
    with pytest.raises(ValueError, match='^Material expansion budget exceeded$'):
        requirements({'i0': 1}, {}, recipes, max_expansions=12)
    assert requirements({'i0': 1}, {}, recipes, max_expansions=13).shortages == {'ore': 1}
    assert len(requirements({'i0': 1}, {'ore': 1}, recipes, max_expansions=12).batches) == 12


def test_long_cycle_and_budget_precedence():
    depth = sys.getrecursionlimit() + 10
    recipes = chain(depth, cycle=True)
    with pytest.raises(ValueError, match='^Material expansion budget exceeded$'):
        requirements({'i0': 1}, {}, recipes, max_expansions=depth)
    with pytest.raises(ValueError, match=r'^Cyclic production dependency: i0 -> i1 -> .* -> i0$'):
        requirements({'i0': 1}, {}, recipes, max_expansions=depth + 1)


def test_branching_shared_coproducts_are_credited_after_ingredients():
    recipes = [Recipe('root', {'b': 1, 'a': 1}, {'root': 1}),
               Recipe('a', {'ore': 1}, {'a': 1, 'shared': 2}),
               Recipe('b', {'shared': 2}, {'b': 1})]
    plan = requirements({'root': 1, 'shared': 1}, {'ore': 2, 'shared': 1}, recipes,
                        reserved={'ore': 1})
    assert plan.batches == {'a': 1, 'b': 1, 'root': 1}
    assert plan.shortages == {}
    assert plan.remaining == {'ore': 0, 'shared': 0, 'root': 0, 'a': 0, 'b': 0}


def test_coproduct_not_available_to_its_own_ingredients():
    recipes = [Recipe('a', {'b': 1}, {'a': 1, 'b': 1})]
    with pytest.raises(ValueError, match='^Cyclic production dependency: a -> b -> b$'):
        requirements({'a': 1}, {}, recipes)


@pytest.mark.parametrize('seed', range(20))
def test_ordinary_bills_match_indexing_reference(seed):
    spec = importlib.util.spec_from_file_location(
        'depth_catalog_fixture', Path(__file__).resolve().parents[1] / 'benchmarks/catalog_fixture.py')
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    old_catalog, _ = fixture.load_reference()
    from jev_factorio.planning.catalog import Catalog
    import copy
    data, demand, inventory, researched = fixture.fixture(12 + seed, seed)
    old = old_catalog.Catalog.from_dict(copy.deepcopy(data))
    new = Catalog.from_dict(copy.deepcopy(data))
    assert dataclasses.asdict(new.material_demands(demand, inventory, researched)) == dataclasses.asdict(
        old.material_demands(demand, inventory, researched))


@pytest.mark.parametrize('recipes, demand, inventory', [
    ([Recipe('a', {}, {'a': 1, 'byproduct': 1e308})], {'a': 2}, {}),
    ([Recipe('a', {}, {'a': 1, 'byproduct': 1e308})], {'a': 1}, {'byproduct': 1e308}),
    ([Recipe('a', {'ore': 1e308}, {'a': 1}),
      Recipe('b', {'ore': 1e308}, {'b': 1})], {'a': 1, 'b': 1}, {}),
])
def test_unrepresentable_product_or_accumulated_quantity_is_rejected(recipes, demand, inventory):
    with pytest.raises(ValueError, match='quantity'):
        requirements(demand, inventory, recipes)
