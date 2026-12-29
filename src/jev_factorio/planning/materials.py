"""Bounded, deterministic material expansion; never ask a model to do arithmetic.

This is an inventory/batch calculator, not a throughput or fluid-network solver.
Recipes must come from a versioned backend export. Alternative recipes require
an explicit selection, and cyclic production requires a different solver.
"""
from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field


def quantities(values: dict[str, float]) -> dict[str, float]:
    result = {}
    for name, value in values.items():
        if not isinstance(name, str) or not name or isinstance(value, bool):
            raise ValueError("Invalid material entry")
        if not isinstance(value, (int, float)) or not 0 <= value <= sys.float_info.max:
            raise ValueError(f"Invalid quantity for {name}")
        result[name] = float(value)
    return result


@dataclass(frozen=True)
class Recipe:
    id: str
    ingredients: dict[str, float]
    products: dict[str, float]
    enabled: bool = True

    def __post_init__(self) -> None:
        quantities(self.ingredients)
        quantities(self.products)
        if not self.id or not self.products or not all(v > 0 for v in self.products.values()):
            raise ValueError("A recipe needs positive outputs")


@dataclass
class MaterialPlan:
    batches: dict[str, int] = field(default_factory=dict)
    shortages: dict[str, float] = field(default_factory=dict)
    remaining: dict[str, float] = field(default_factory=dict)


def requirements(demand: dict[str, float], inventory: dict[str, float],
                 recipes: list[Recipe], selected: dict[str, str] | None = None,
                 reserved: dict[str, float] | None = None,
                 max_expansions: int = 1000, *,
                 max_quantity: int | None = None) -> MaterialPlan:
    """Expand demand once per consumed unit, accounting for batch co-products."""
    limit = sys.float_info.max if max_quantity is None else min(max_quantity, sys.float_info.max)
    demand, stock = quantities(demand), quantities(inventory)
    for item, amount in quantities(reserved or {}).items():
        if amount > stock.get(item, 0):
            raise ValueError(f"Reservation exceeds inventory: {item}")
        stock[item] = stock.get(item, 0) - amount
    if len({r.id for r in recipes}) != len(recipes):
        raise ValueError("Duplicate recipe IDs")
    selected = selected or {}
    # Invocation-local: a caller may change recipes, enabled flags, inventory,
    # reservations, or selections before the next expansion. No global memo.
    by_product = {}
    for recipe in recipes:
        if recipe.enabled:
            for item in recipe.products:
                by_product.setdefault(item, []).append(recipe)
    by_product = {item: tuple(choices) for item, choices in by_product.items()}
    result = MaterialPlan()
    expansions = 0

    def checked_quantity(item: str, value: float) -> float:
        if not 0 <= value <= limit:
            raise ValueError(f"Unrepresentable quantity for {item}")
        return value

    def scaled_quantity(item: str, value: float, count: int) -> float:
        try:
            scaled = value * count
        except OverflowError as exc:
            raise ValueError(f"Unrepresentable quantity for {item}") from exc
        return checked_quantity(item, scaled)

    # Finish frames defer production credits until all ingredients have been
    # consumed, just as returning from a recursive call would. The active path
    # tracks only ancestors of the current depth-first traversal.
    work: list[tuple[str, str, float, Recipe | None, int]] = [
        ("consume", item, amount, None, 1)
        for item, amount in reversed(sorted(demand.items()))
    ]
    path: list[str] = []
    active: set[str] = set()
    while work:
        operation, item, amount, recipe, count = work.pop()
        if operation == "finish":
            assert recipe is not None
            result.batches[recipe.id] = result.batches.get(recipe.id, 0) + count
            for product, produced in recipe.products.items():
                total = scaled_quantity(product, produced, count)
                stock[product] = checked_quantity(product, stock.get(product, 0) + total)
            stock[item] -= amount
            path.pop()
            active.remove(item)
            continue
        amount = scaled_quantity(item, amount, count)
        # Check combined supply before subtraction can hide a rounded total.
        available = min(checked_quantity(item, stock.get(item, 0)), amount)
        stock[item] = stock.get(item, 0) - available
        amount -= available
        if amount <= 1e-9:
            continue
        expansions += 1
        if expansions > max_expansions:
            raise ValueError("Material expansion budget exceeded")
        if item in active:
            raise ValueError(f"Cyclic production dependency: {' -> '.join((*path, item))}")
        choices = by_product.get(item, ())
        if item in selected:
            choices = [r for r in choices if r.id == selected[item]]
            if not choices:
                raise ValueError(f"Selected recipe is unavailable for {item}")
        if len(choices) > 1:
            raise ValueError(f"Select an alternative recipe explicitly for {item}")
        if not choices:
            result.shortages[item] = checked_quantity(
                item, result.shortages.get(item, 0) + amount)
            continue
        recipe = choices[0]
        required_batches = amount / recipe.products[item]
        if not math.isfinite(required_batches):
            raise ValueError(f"Nonfinite recipe batch count for {item}")
        count = math.ceil(required_batches)
        checked_quantity(item, count)
        path.append(item)
        active.add(item)
        work.append(("finish", item, amount, recipe, count))
        for ingredient, required in reversed(sorted(recipe.ingredients.items())):
            work.append(("consume", ingredient, required, None, count))

    result.remaining = stock
    return result
