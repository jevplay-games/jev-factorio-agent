"""Opt-in consolidated read path over the unchanged native mutation contract."""
from __future__ import annotations

import math
from importlib.resources import files

from .native_factory import NativeFactory
from ..observation import parse_snapshot


def _finite_number(value):
    """Accept finite JSON-style numbers without bool or huge-int coercion leaks."""
    if type(value) not in {int, float}:
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


def _finite_distance(x, y, player_position):
    if (not _finite_number(x) or not _finite_number(y)
            or not isinstance(player_position, (tuple, list)) or len(player_position) != 2
            or not all(_finite_number(value) for value in player_position)):
        return None
    try:
        distance = math.hypot(float(x) - float(player_position[0]),
                              float(y) - float(player_position[1]))
    except (OverflowError, TypeError, ValueError):
        return None
    return distance if math.isfinite(distance) else None


def invalidate_discovery(native):
    """Invalidate an observer through forwarding wrappers, if one is present."""
    invalidate = getattr(native, "invalidate_discovery", None)
    if callable(invalidate):
        invalidate()


class ObservedFactory(NativeFactory):
    def __init__(self, backend):
        super().__init__(backend)
        self._discovery_epoch = 0
        if getattr(backend, '_native_attachment', None) is not None:
            from .native_attachment import require_asset
            require_asset(backend._native_attachment, 'observation')
            require_asset(backend._native_attachment, 'observation_v2')
        else:
            self.command(files("jev_factorio").joinpath("lua/observation.lua").read_text())
            from .native_attachment import WATER_ORIGIN_OBSERVATION_ASSET
            ready = self.command(
                files("jev_factorio").joinpath("lua/" + WATER_ORIGIN_OBSERVATION_ASSET).read_text())
            if ready.strip() != 'JEV_ATOMIC_READY|2':
                raise RuntimeError('Native coherent observation negotiation failed')
        self.coherent_observation_version = 2

    def invalidate_discovery(self):
        self._discovery_epoch += 1

    def execute(self, action, parameters, trace=None):
        # Invalidate before attempted topology/mining changes, including ambiguous failures.
        if action not in {"factory_insert", "factory_extract", "factory_wait",
                          "factory_craft", "factory_craft_job", "factory_research"}:
            self.invalidate_discovery()
        return super().execute(action, parameters, trace=trace)

    def observe(self, snapshot):
        if getattr(self, 'coherent_observation_version', None) == 2:
            from .atomic_observation import observe_atomic
            return observe_atomic(self, snapshot)
        from fle.env import Position, Resource
        from ..craft_jobs import parse_craft_actor_observation_failure

        profile = self.backend._observation_profile
        raw = self.call("observation_snapshot", self._discovery_epoch)
        failure = parse_craft_actor_observation_failure(raw)
        if failure is not None:
            raise failure
        result = parse_snapshot(raw, profile)
        factory = result.get("factory")
        if not isinstance(factory, dict) or result.get("session_id") != snapshot.session_id:
            raise ValueError("Consolidated observation session changed")
        runtime = factory.get("acceptance_runtime", {})
        if (not isinstance(runtime, dict) or runtime.get("session_id") != snapshot.session_id
                or factory.get("player_bound") is not True or factory.get("player_connected") is not True):
            raise ValueError("Consolidated observation player binding changed")
        for key in ("actor_unit", "surface_index"):
            if (type(result.get(key)) is not int or result[key] <= 0
                    or type(runtime.get(key)) is not int or result[key] != runtime[key]):
                raise ValueError("Consolidated observation actor changed")
        if type(factory.get("tick")) is not int or factory["tick"] < snapshot.tick:
            raise ValueError("Consolidated observation tick regressed")
        for name in ("entities", "receipts"):
            if factory.get(name) == []:
                factory[name] = {}
            if not isinstance(factory.get(name), dict):
                raise ValueError("Invalid authoritative factory observation")
        targets = result.get("targets")
        if targets == []:  # Factorio serializes an empty Lua table as an array.
            targets = {}
        if not isinstance(targets, dict) or set(targets) - {"wood", "coal", "iron-ore", "copper-ore", "stone"}:
            raise ValueError("Invalid discovery targets")
        resources = self.backend._resources.copy()
        distances = snapshot.nearby_resources.copy()
        factory["fair_resource_targets"] = {}
        for item in ("wood", "coal", "iron-ore", "copper-ore", "stone"):
            resources.pop(item, None)
            distances.pop(item, None)
            value = targets.get(item)
            if value is None:
                continue
            position = value.get("position", {}) if isinstance(value, dict) else {}
            coordinates = [position.get(axis) for axis in ("x", "y")]
            if (any(not _finite_number(v) for v in coordinates)
                    or type(value.get("surface_index")) is not int or value["surface_index"] <= 0
                    or value.get("surface_index") != result["surface_index"]
                    or not isinstance(value.get("name"), str) or not value["name"]
                    or (item != "wood" and value["name"] != item)):
                raise ValueError("Invalid consolidated discovery identity")
            location = Position(x=coordinates[0], y=coordinates[1])
            distance = _finite_distance(location.x, location.y, snapshot.player_position)
            if distance is None:
                raise ValueError("Invalid consolidated discovery coordinates")
            resources[item] = location
            distances[item] = distance
            factory["fair_resource_targets"][item] = {key: value[key] for key in ("position", "surface_index", "name")}
        for item, resource in (("water", Resource.Water), ("crude-oil", Resource.CrudeOil)):
            resources.pop(item, None)
            distances.pop(item, None)
            try:
                location = self.backend._tools.nearest(resource)
                x, y = location.x, location.y
                distance = _finite_distance(x, y, snapshot.player_position)
                if distance is None:
                    continue
                resources[item] = location
                distances[item] = distance
            except Exception:
                pass  # Unknown discovery never becomes free material or an execution precondition.
        if self.backend._drill is not None:
            drop = self.backend._drill.drop_position
            for role, entity in factory["entities"].items():
                position = entity["position"]
                if (entity["name"] == "wooden-chest"
                        and abs(position["x"] - drop.x) < .5
                        and abs(position["y"] - drop.y) < .5):
                    factory["drill_output_role"] = role
                    break
        if not isinstance(factory.get("entities"), dict) or not isinstance(factory.get("receipts"), (dict, list)):
            raise ValueError("Invalid authoritative factory observation")
        researched = factory["researched"] or []
        victory = factory["rockets_launched"] > factory["rocket_baseline"]
        game_version = self.catalog.version
        counts = result.get("cache", {})
        increments = {}
        for key in ("hits", "misses"):
            if type(counts.get(key)) is not int or not 0 <= counts[key] <= 5:
                raise ValueError("Invalid discovery cache diagnostics")
            increments[key] = profile.cache[key] + counts[key]

        # Publish only after every field and diagnostic has been evaluated.
        self.backend._resources.clear()
        self.backend._resources.update(resources)
        snapshot.nearby_resources.clear()
        snapshot.nearby_resources.update(distances)
        snapshot.factory = factory
        snapshot.game_version = game_version
        snapshot.researched = researched
        snapshot.victory = victory
        snapshot.victory_source = "native:base-game-rocket-launch" if victory else None
        snapshot.tick = factory["tick"]
        for key, value in increments.items():
            profile.cache[key] = value
        return snapshot
