"""Bounded material forecasts; only carried, unreserved stock is spendable.

Machine inputs are not a bag of free raw material. For supported deterministic
solid recipes they are credited as future products, separately from the one
in-flight batch. Forecasts never authorize a native action or its verifier.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .materials import quantities

MAX_SAFE_INTEGER = 2**53 - 1


class SupplyValidationError(ValueError):
    reason = 'Invalid supply evidence'

    def __init__(self) -> None:
        super().__init__(self.reason)


class SupplyAliasConflict(SupplyValidationError):
    reason = 'Conflicting supply alias observations'


def _quantities(values: dict[str, float]) -> dict[str, float]:
    """Translate unrepresentable numbers into the normal validation error."""
    try:
        converted = quantities(values)
    except OverflowError as exc:
        raise ValueError('Unrepresentable material quantity') from exc
    # Even finite floats can round an integer across a batch boundary.
    if converted != values:
        raise ValueError('Unrepresentable material quantity')
    return converted


@dataclass(frozen=True)
class _QueuedProduction:
    """One supported recipe's input-backed forecast, before identity deduplication."""
    product: str
    output: float
    batches: int
    ingredients: tuple[tuple[str, float], ...]


def _queued_production(machine: dict, catalog) -> _QueuedProduction | None:
    """Shared arithmetic for forecast products and the inputs already funding them."""
    recipe = catalog.recipes.get(machine.get('recipe', ''), {})
    ingredients, products = recipe.get('ingredients', []), recipe.get('products', [])
    if (not ingredients or len(products) != 1 or products[0].get('type') != 'item'
            or type(products[0].get('probability', 1)) not in {int, float}
            or products[0].get('probability', 1) != 1
            or any(i.get('type') != 'item' for i in ingredients)):
        return None
    names = [ingredient['name'] for ingredient in ingredients]
    if len(set(names)) != len(names):
        raise ValueError('Ambiguous queued recipe ingredients')
    product = products[0]['name']
    output = _quantities({product: products[0].get('amount', 0)})[product]
    amounts = _quantities({i['name']: i.get('amount', 0) for i in ingredients})
    if output <= 0 or any(amount <= 0 for amount in amounts.values()):
        raise ValueError('Queued recipe quantities must be positive')
    stock = _quantities(machine.get('input', {}))
    ratios = [stock.get(name, 0) / amount for name, amount in amounts.items()]
    if not all(math.isfinite(ratio) for ratio in ratios):
        raise ValueError('Unrepresentable queued batches')
    queued = min(math.floor(ratio) for ratio in ratios)
    try:
        totals = [queued * output, *(queued * amount for amount in amounts.values())]
        if machine.get('crafting') is True:
            totals.append(totals[0] + output)
    except OverflowError as exc:
        raise ValueError('Unrepresentable queued production') from exc
    if not all(math.isfinite(total) for total in totals):
        raise ValueError('Unrepresentable queued production')
    return _QueuedProduction(product, output, queued, tuple(amounts.items()))


def uncommitted_input(machine: dict, catalog, item: str, *, require_supported: bool = False) -> float:
    """Input left AFTER the complete queued batches credited by SupplyLedger.

    A net material bill has already consumed the corresponding forecast products.
    Only this residue can reduce its additional ingredient demand. An in-flight
    batch consumes inputs before the observed input inventory and is therefore
    not subtracted again. This is a forecast credit, never spendable actor stock.
    """
    stock = _quantities(machine.get('input', {})).get(item, 0)
    queued = _queued_production(machine, catalog)
    if queued is None and require_supported:
        raise ValueError('Unsupported queued destination recipe')
    pledged = (queued.batches * dict(queued.ingredients).get(item, 0)
               if queued is not None else 0)
    return max(0, stock - pledged)


@dataclass
class SupplyLedger:
    carried: dict[str, float] = field(default_factory=dict)
    reserved: dict[str, float] = field(default_factory=dict)
    collectible: dict[str, float] = field(default_factory=dict)
    machine_inputs: dict[str, float] = field(default_factory=dict)
    queued_output: dict[str, float] = field(default_factory=dict)
    in_flight_output: dict[str, float] = field(default_factory=dict)
    acknowledged_output: dict[str, float] = field(default_factory=dict)
    locked_inventory: dict[str, float] = field(default_factory=dict)

    @classmethod
    def capture_inventory(cls, snapshot, *, reserved=None, job=None) -> SupplyLedger:
        """Account for carried stock and locks without consulting machine forecasts."""
        from ..launch_readiness import reserved as payload_reserve
        commitments = _quantities(reserved or {})
        for item, amount in payload_reserve(snapshot).items():
            commitments[item] = commitments.get(item, 0) + amount
        ledger = cls(carried=_quantities(snapshot.inventory), reserved=commitments)
        for item, count in ledger.reserved.items():
            if count > ledger.carried.get(item, 0):
                raise ValueError('Reservation exceeds carried supply')
            ledger.carried[item] -= count
        if job is not None:
            for item, count in job.outputs.items():
                ledger.locked_inventory[item] = ledger.carried.pop(item, 0)
                ledger.acknowledged_output[item] = job.baseline[item] + count
        return ledger

    @classmethod
    def capture(cls, snapshot, catalog, *, reserved=None, job=None) -> SupplyLedger:
        ledger = cls.capture_inventory(snapshot, reserved=reserved, job=job)
        # Aliases for one native inventory must not multiply forecast supply.
        buckets = {}
        observations = {}
        def credit(category, identity, item, count):
            count = _quantities({item: count})[item]
            key = category, identity, item
            buckets[key] = max(buckets.get(key, 0), count)
        from ..coal_supply import private_source_roles
        network_sources = private_source_roles(snapshot)
        for role, machine in sorted(snapshot.factory.get('entities', {}).items()):
            if role in network_sources:
                continue  # Paid source stock belongs to its coal network.
            if 'successors' in snapshot.factory:
                from ..successors import private_output
                if private_output(role, snapshot):
                    continue  # Uncollected qualification/trial stock is not general forecast supply.
            unit = machine.get('unit_number')
            identity = ('unit', unit) if type(unit) is int and unit > 0 else ('role', role)
            # Compare the evidence before combining categories: independent maxima
            # could otherwise assemble a forecast no observation supports.
            facts = (machine.get('recipe', ''),
                     {k: v for k, v in _quantities(machine.get('input', {})).items() if v},
                     {k: v for k, v in _quantities(machine.get('output', {})).items() if v},
                     machine.get('crafting') is True)
            if identity in observations and observations[identity] != facts:
                raise SupplyAliasConflict()
            observations[identity] = facts
            for item, count in machine.get('output', {}).items():
                credit('collectible', identity, item, count)
            for item, count in machine.get('input', {}).items():
                credit('machine_inputs', identity, item, count)
            queued = _queued_production(machine, catalog)
            if queued is None:
                continue
            credit('queued_output', identity, queued.product, queued.batches * queued.output)
            if machine.get('crafting') is True:
                credit('in_flight_output', identity, queued.product, queued.output)
        for (category, _, item), count in buckets.items():
            target = getattr(ledger, category)
            target[item] = _quantities({item: target.get(item, 0) + count})[item]
        return ledger

    def forecast_stock(self) -> dict[str, float]:
        result = dict(self.carried)
        for category in (self.collectible, self.queued_output, self.in_flight_output,
                         self.acknowledged_output):
            for item, count in category.items():
                result[item] = _quantities({item: result.get(item, 0) + count})[item]
        return result

    def summary(self) -> dict:
        return {name: dict(getattr(self, name)) for name in self.__dataclass_fields__}


def horizon_demands(snapshot, catalog, goal: str, item: str, amount: int) -> dict[str, int]:
    """Current task plus at most two upcoming science batches, never a rocket BOM."""
    result = {item: math.ceil(amount)}
    if goal != 'rocket_launch':
        return result
    factory = snapshot.factory
    try:
        tech = catalog.technologies.get(factory.get('research', ''), {})
        progress = factory.get('research_progress')
        if (isinstance(tech, dict) and tech and not tech.get('trigger')
                and type(progress) in {int, float} and math.isfinite(progress)
                and 0 <= progress <= 1):
            count = tech.get('count')
            ingredients = tech.get('ingredients')
            if (type(count) is int and count > 0 and math.isfinite(count)
                    and isinstance(ingredients, list)
                    and isinstance(factory.get('entities', {}), dict)):
                bounded = ingredients[:8]
                lab = factory.get('entities', {}).get('utility:lab', {})
                stock = lab.get('input', {}) if isinstance(lab, dict) else None
                pending = {}
                valid = isinstance(stock, dict)
                for ingredient in bounded:
                    if not valid or not isinstance(ingredient, dict):
                        valid = False
                        break
                    name, pack_amount = ingredient.get('name'), ingredient.get('amount')
                    if (not isinstance(name, str) or not name or name in pending
                            or ingredient.get('type', 'item') != 'item'
                            or type(pack_amount) is not int or pack_amount <= 0
                            or not math.isfinite(pack_amount)
                            or any(ingredient.get(key) is not None for key in (
                                'amount_min', 'amount_max', 'shared_probability', 'percent_spoiled',
                                'quality_min', 'quality_max', 'quality_change'))
                            or any(ingredient.get(key) is not None and
                                   (type(ingredient[key]) not in {int, float} or
                                    ingredient[key] != expected)
                                   for key, expected in (('probability', 1),
                                       ('independent_probability', 1), ('extra_count_fraction', 0)))):
                        valid = False
                        break
                    have = stock.get(name, 0)
                    if (type(have) not in {int, float} or not math.isfinite(have)
                            or have < 0 or have % 1 != 0):
                        valid = False
                        break
                    units = count * (1 - progress)
                    product = units * pack_amount
                    if not math.isfinite(units) or not math.isfinite(product):
                        valid = False
                        break
                    # Partial progress is an approximate observation; on large
                    # bills its rounding error can amount to whole packs.
                    if count * pack_amount > MAX_SAFE_INTEGER:
                        if 0 < progress < 1:
                            valid = False
                            break
                        product = count * pack_amount * (1 - int(progress))
                    remaining = math.ceil(product)
                    pending[name] = min(40, max(0, remaining - int(have)))
                if valid:
                    for name, wanted in pending.items():
                        if wanted:
                            result[name] = max(result.get(name, 0), wanted)
    except (KeyError, TypeError, ValueError, OverflowError):
        pass  # Optional science lookahead cannot suppress the immediate task.
    if item == 'coal':
        due = {}
        entities = factory.get('entities', {})
        for role, machine in (entities.items() if isinstance(entities, dict) else ()):
            if not isinstance(machine, dict):
                continue
            name = machine.get('name', '')
            if (catalog.machines.get(name, {}).get('burner') or name in {
                    'boiler', 'burner-inserter', 'burner-mining-drill'}):
                fuel = machine.get('fuel', {}).get('coal', 0)
                target = 5 if name in {'burner-inserter', 'burner-mining-drill'} else 50
                if fuel < (2 if target == 5 else 5):
                    key = machine.get('unit_number', role)
                    due[key] = max(due.get(key, 0), target - fuel)
        result[item] = max(result[item], min(50, sum(due.values())))
    return result
