"""Version-bound native recipe and technology facts, separate from model advice."""
from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType

from .materials import MaterialPlan, Recipe, quantities, requirements


@dataclass(frozen=True)
class Catalog:
    version: str
    recipes: dict
    technologies: dict
    machines: dict
    hand_categories: dict
    stack_sizes: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict) -> Catalog:
        if not str(data.get("version", "")).startswith("2.0."):
            raise ValueError("Native campaign currently requires Factorio 2.0")
        if set(data.get("mods", {})) - {"base", "core"}:
            raise ValueError("Native campaign currently supports unmodified base-game recipes")
        for key in ("recipes", "technologies", "machines", "hand_categories"):
            if not isinstance(data.get(key), dict):
                raise ValueError(f"Invalid native catalog field: {key}")
        if len(data["recipes"]) > 10000 or len(data["technologies"]) > 10000:
            raise ValueError("Native catalog exceeds the supported budget")
        for name, recipe in data["recipes"].items():
            if recipe["name"] != name or not isinstance(recipe["category"], str):
                raise ValueError("Recipe identity mismatch")
            quantities({entry["name"]: entry["amount"] for entry in recipe["ingredients"]})
        stack_sizes = data.get("stack_sizes", {})
        if not isinstance(stack_sizes, dict) or any(
            type(size) is not int or size < 1 for size in stack_sizes.values()
        ):
            raise ValueError("Invalid native item stack sizes")
        return cls(data["version"], data["recipes"], data["technologies"],
                   data["machines"], data["hand_categories"], stack_sizes)

    def unlocks(self, recipe: str) -> list[str]:
        return sorted(
            name for name, tech in self.technologies.items()
            if any(effect.get("type") == "unlock-recipe" and effect.get("recipe") == recipe
                   for effect in tech["effects"])
        )

    def enabled(self, recipe: dict, researched: list[str]) -> bool:
        return recipe["enabled"] or bool(set(self.unlocks(recipe["name"])) & set(researched))

    @staticmethod
    def _select_recipe(item: str, choices) -> dict:
        alternatives = {
            "petroleum-gas": "basic-oil-processing",
            "heavy-oil": "advanced-oil-processing",
            "light-oil": "advanced-oil-processing",
            "solid-fuel": "solid-fuel-from-petroleum-gas",
        }
        preferred = alternatives.get(item, item)
        named = [recipe for recipe in choices if recipe["name"] == preferred]
        if named:
            return named[0]
        if len(choices) != 1:
            raise ValueError(f"No unambiguous deterministic native recipe for {item}")
        return choices[0]

    def recipe_for(self, item: str) -> dict:
        choices = [
            recipe for recipe in self.recipes.values() if not recipe.get("hidden")
            and any(product["name"] == item and product.get("probability", 1) == 1
                    and product.get("amount", 0) > 0 for product in recipe["products"])
        ]
        return self._select_recipe(item, choices)

    @staticmethod
    def _indexed_products(recipe):
        if recipe.get('hidden'):
            return ()
        # Match recipe_for's any(): each recipe appears at most once.
        return dict.fromkeys(product['name'] for product in recipe['products']
                             if product.get('probability', 1) == 1
                             and product.get('amount', 0) > 0)

    def _product_index(self):
        by_product = {}
        for recipe in self.recipes.values():
            for item in self._indexed_products(recipe):
                by_product.setdefault(item, []).append(recipe)
        return MappingProxyType({item: tuple(rows) for item, rows in by_product.items()})

    @staticmethod
    def _technology_unlocks(technology):
        return {effect.get('recipe') for effect in technology['effects']
                if effect.get('type') == 'unlock-recipe' and isinstance(effect.get('recipe'), str)}

    def _decision_indexes(self):
        """Read-only lookup structures for ONE synchronous material expansion.

        Catalog's public dictionaries remain compatible with existing callers.
        Never retain these indexes across calls: catalog/research updates and
        caller edits must be visible on the very next decision. Recipe values
        are not a cached affordability, placement, or world-state decision.
        """
        unlocked_by = {}
        for name, technology in self.technologies.items():
            for recipe in self._technology_unlocks(technology):
                unlocked_by.setdefault(recipe, []).append(name)
        return (self._product_index(),
                MappingProxyType({name: tuple(sorted(rows))
                                  for name, rows in unlocked_by.items()}))

    def material_plan(self, item: str, amount: int, inventory: dict,
                      researched: list[str]) -> MaterialPlan:
        return self.material_demands({item: amount}, inventory, researched)

    @staticmethod
    def _material_recipe(recipe, unlocked_by, researched_now):
        enabled = recipe['enabled'] or any(
            name in researched_now for name in unlocked_by.get(recipe['name'], ()))
        if (not enabled or recipe.get('hidden') or not recipe['products']
                or 'barrel' in recipe['name']
                or any(product.get('probability', 1) != 1 or product.get('amount', 0) <= 0
                       for product in recipe['products'])):
            return None
        return Recipe(recipe['name'],
                      {entry['name']: entry['amount'] for entry in recipe['ingredients']},
                      {entry['name']: entry['amount'] for entry in recipe['products']})

    def material_demands(self, demand: dict[str, int], inventory: dict,
                         researched: list[str], *, max_quantity: int | None = None) -> MaterialPlan:
        """Expand several tasks against one shared stock ledger."""
        recipes, selected = [], {}
        by_product, unlocked_by = self._decision_indexes()
        researched_now = frozenset(researched)
        selections = {}
        for recipe in self.recipes.values():
            material = self._material_recipe(recipe, unlocked_by, researched_now)
            if material is None:
                continue
            recipes.append(material)
            for product in recipe["products"]:
                item = product["name"]
                if item not in selections:
                    try:
                        selections[item] = self._select_recipe(item, by_product.get(item, ()))["name"]
                    except ValueError:
                        selections[item] = None
                if selections[item] is not None:
                    selected[item] = selections[item]
        return requirements(demand, inventory, recipes, selected=selected,
                            max_quantity=max_quantity)
