"""Snapshot-local service admission, never a path promise or inventory authority."""
from __future__ import annotations

import math
import re
from collections import Counter

from .. import coal_supply, input_routes, mining_outposts, solid_routes
from .scheduling import SERVICE_TICKS, TRAVEL_TICKS_PER_TILE, research_schedule

MAX_EXTRA_TICKS = 900
MAX_LEG_TILES = 8
MAX_DEADLINE_ENTITIES = 64

OUTPOST_SUPPORT = {
    mining_outposts.role(resource, part): (prototype, part == 'drill')
    for resource in mining_outposts.RESOURCES
    for part, prototype in mining_outposts.PARTS.items()
}


def _valid_unit(unit: str) -> bool:
    # Bound the decimal string before converting untrusted snapshot data.
    return (re.fullmatch(r'[1-9][0-9]{0,15}', unit) is not None
            and solid_routes.integer(int(unit), 1))


def _belt_support(part: str, name: str, limit: int) -> bool | None:
    match = re.fullmatch(r'belt:([1-9][0-9]?)', part)
    if match and name == 'transport-belt' and int(match[1]) <= limit:
        return False
    return None


def native_support(role: str, name: str) -> bool | None:
    """Return known native support fuel behavior, or None if not recognized."""
    fixed = {'utility:water': ('offshore-pump', False),
             'utility:engine': ('steam-engine', False),
             'utility:lab': ('lab', False),
             'utility:boiler': ('boiler', True),
             'utility:pumpjack': ('pumpjack', False),
             'utility:landing-pad': ('cargo-landing-pad', False),
             'bootstrap-output:iron-ore': ('wooden-chest', False)}
    if role.startswith('outpost:'):
        expected, fuel = OUTPOST_SUPPORT.get(role, (None, None))
        return fuel if name == expected else None
    if role in fixed:
        expected, fuel = fixed[role]
        return fuel if name == expected else None
    if re.fullmatch(r'buffer:[^:\s]+:[^:\s]+', role):
        return False if name == 'storage-tank' else None

    kind, _, identity = role.partition(':')
    if kind == 'coal':
        # Consumers can themselves contain colons, so identify the part from the end.
        match = re.fullmatch(r'(.{1,48}):(chest|drill|send|receive|belt:[0-9]{1,2})', identity)
        if not match:
            return None
        consumer, part = match.groups()
        if not solid_routes.text(consumer, 48) or consumer.startswith('coal:'):
            return None
        if part in coal_supply.PARTS:
            return False if name == coal_supply.PARTS[part] else None
    elif kind == 'solid':
        fields = identity.split(':', 4)
        if len(fields) != 5:
            return None
        source, target, item, destination, part = fields
        if (not _valid_unit(source) or not _valid_unit(target) or source == target
                or not solid_routes.text(item, 64) or any(c.isspace() for c in item)
                or destination not in {'input', 'fuel'}
                or (destination == 'fuel' and item != 'coal')):
            return None
    elif kind == 'input':
        unit, _, part = identity.partition(':')
        if not _valid_unit(unit):
            return None
        if part == 'inserter':
            return True if name == 'burner-inserter' else None
        if part == 'drill':
            return True if name == 'burner-mining-drill' else None
        return _belt_support(part, name, input_routes.MAX_BELTS)
    else:
        if not _valid_unit(identity):
            return None
        if kind == 'stock' and name in {'wooden-chest', 'iron-chest', 'steel-chest'}:
            return False
        if kind == 'output-chest' and name == 'wooden-chest':
            return False
        if kind == 'output-arm' and name == 'burner-inserter':
            return True
        return None

    if part in {'send', 'receive'}:
        return False if name == 'inserter' else None
    return _belt_support(part, name, solid_routes.MAX_BELTS)


def finite_number(value):
    # Python integers are finite without conversion to a bounded float.
    return type(value) is int or (type(value) is float and math.isfinite(value))


def position(value):
    if isinstance(value, dict):
        value = [value.get('x'), value.get('y')]
    try:
        if (isinstance(value, (tuple, list)) and len(value) == 2
                and all(type(v) in {int, float} and math.isfinite(v) for v in value)):
            return tuple(value)
    except OverflowError:
        pass
    return None


def travel(start, end):
    if start is None or end is None:
        return None
    try:
        distance = sum(abs(a - b) for a, b in zip(start, end))
        ticks = distance * TRAVEL_TICKS_PER_TILE
        if not math.isfinite(distance) or not math.isfinite(ticks):
            return None
        return distance, math.ceil(ticks) + SERVICE_TICKS
    except (OverflowError, ValueError):
        return None


def carried_stock(planner) -> dict:
    """Intersect current observed stock with the planner's reservation-aware ledger.

    Collections and acknowledged craft output never add to this budget. Missing
    ledger evidence cannot authorize an extra delivery. The original first action
    still uses the ordinary controller's fresh preconditions. The ledger uses
    floats; rounding down never borrows a fractional reserved item.
    """
    carried = getattr(getattr(planner, 'ledger', None), 'carried', {})
    return {item: math.floor(min(count, carried.get(item, 0)))
            for item, count in planner.snapshot.inventory.items()
            if all(finite_number(v) and v >= 0
                   for v in (count, carried.get(item, 0)))}


class ServiceBudget:
    """Keep the original action first; limit only optional appended transfers."""
    def __init__(self, planner, first, cell):
        self.snapshot = planner.snapshot
        self.entities = self.snapshot.factory.get('entities', {})
        self.first_role = first.parameters['role']
        self.origin = position(self.entities.get(self.first_role, {}).get('position'))
        player = position(self.snapshot.player_position)
        first_travel = travel(player, self.origin)
        self.first_ticks = first_travel[1] if first_travel is not None else None
        self.extra_ticks = 0
        self.rejections = Counter()
        self.deadline = None
        self.unknown_deadline = False
        try:
            self.science = research_schedule(self.snapshot, planner.catalog)
        except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            self.science = []
            self.unknown_deadline = True
        if self.snapshot.factory.get('research') and not self.science:
            self.unknown_deadline = True
        for row in self.science:
            if row['amount'] and self.first_role != 'utility:lab':
                if row['deadline_tick'] is None:
                    self.unknown_deadline = True
                else:
                    self.deadline = min(self.deadline, row['deadline_tick']) if self.deadline is not None else row['deadline_tick']
        self.other_emergency = len(self.entities) > MAX_DEADLINE_ENTITIES
        # Do not sort or scan an unbounded role set just to reject extra service.
        if not self.other_emergency:
            for role, machine in self.entities.items():
                if not isinstance(role, str) or not role.strip():
                    self.other_emergency = True
                    break
                if role in cell:
                    continue
                if not isinstance(machine, dict) or not isinstance(machine.get('name'), str):
                    self.other_emergency = True
                    break
                name = machine['name']
                if name == 'boiler' and role != 'utility:boiler':
                    self.other_emergency = True
                    break
                support = native_support(role, name)
                # Reserved support roles must match their native prototype even
                # if a different name happens to exist in the machine catalog.
                reserved = (role in {'utility:water', 'utility:engine', 'utility:lab', 'utility:boiler',
                                     'utility:pumpjack', 'utility:landing-pad'}
                            or role.startswith(('output-chest:', 'output-arm:', 'input:', 'coal:',
                                                'solid:', 'stock:', 'bootstrap-output:',
                                                'outpost:', 'buffer:')))
                if support is None and reserved:
                    self.other_emergency = True
                    break
                # Snapshot entities are the native ownership registry. Poles can
                # have arbitrary registered roles, but must have a native identity.
                if (support is None and name in {'small-electric-pole', 'medium-electric-pole',
                                                 'big-electric-pole', 'substation'}
                        and solid_routes.integer(machine.get('unit_number'), 1)):
                    support = False
                if support is None:
                    prototype = planner.catalog.machines.get(name)
                    if not isinstance(prototype, dict) or type(prototype.get('burner')) is not bool:
                        self.other_emergency = True
                        break
                    if prototype['burner'] and type(machine.get('crafting')) is not bool:
                        self.other_emergency = True
                        break
                    needs_fuel = prototype['burner'] and machine['crafting']
                else:
                    needs_fuel = support
                if needs_fuel:
                    # Native empty fuel inventories omit coal; absence is zero,
                    # while malformed measurements cannot establish safe slack.
                    fuel_inventory = machine.get('fuel', {})
                    fuel = fuel_inventory.get('coal', 0) if isinstance(fuel_inventory, dict) else None
                    if not finite_number(fuel) or fuel < 2:
                        self.other_emergency = True
                        break

    def admit(self, step) -> bool:
        target = position(self.entities.get(step.parameters['role'], {}).get('position'))
        reason = None
        if self.origin is None or target is None or self.first_ticks is None:
            reason = 'unknown_geometry'
        elif self.other_emergency:
            reason = 'other_cell_emergency'
        elif self.unknown_deadline and self.first_role != 'utility:lab':
            reason = 'unknown_research_deadline'
        else:
            leg = travel(self.origin, target)
            if leg is None:
                self.rejections['unknown_geometry'] += 1
                return False
            distance, duration = leg
            proposed = self.extra_ticks + duration
            if distance > MAX_LEG_TILES:
                reason = 'service_leg_budget'
            elif proposed > MAX_EXTRA_TICKS:
                reason = 'service_time_budget'
            elif (self.deadline is not None
                    and self.snapshot.tick + self.first_ticks + proposed >= self.deadline):
                reason = 'research_refill_deadline'
            if reason is None:
                self.origin, self.extra_ticks = target, proposed
                return True
        self.rejections[reason] += 1
        return False

    def summary(self) -> dict:
        return {'schema': 1, 'observed_tick': self.snapshot.tick,
                'scope': 'same_cell_paid_service', 'first_role': self.first_role,
                'first_ticks_estimate': self.first_ticks,
                'extra_ticks_estimate': self.extra_ticks,
                'max_extra_ticks': MAX_EXTRA_TICKS, 'max_leg_tiles': MAX_LEG_TILES,
                'research_deadline_tick': self.deadline,
                'rejections': dict(self.rejections),
                'estimate_basis': 'Manhattan_distance_and_declared_policy_not_native_timing',
                'collections_are_spendable': False}
