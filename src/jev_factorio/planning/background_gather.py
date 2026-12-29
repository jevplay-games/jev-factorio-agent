"""Checkpoint evidence for an interrupted, single-step background gather.

A partial reconciliation is a failed plan, never a verified step. Keep its
terminal witness in bounded history, not in the successful-attempt ledger.
Neither the observation alone nor a dispatch diagnostic proves a harvest.
"""
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime

from ..blocked_persistence import _source
from ..factory_contract import canonical_resource_site
from ..memory import CampaignMemory
from ..skills import Plan
from ..state import GameSnapshot
from ..telemetry import fingerprint, validate_attempt
from .factory import FactoryPlanner


_PREPARED = "background_gather_prepared"
_SETTLED = "background_gather_settled"
_PROGRESS = "gather_partial_progress"
_INVALID = (AttributeError, IndexError, KeyError, OverflowError, TypeError, ValueError)


def _binding(memory, snapshot, source, plan, attempt):
    """Rebuild the write-ahead identity, never inferring the original actor on resume."""
    validate_attempt(attempt)
    step = plan.steps[0]
    params = step.parameters or {}
    quantity = params.get("quantity")
    if (len(plan.steps) != 1 or step.action != "factory_gather" or step.effect != "inventory"
            or plan.goal != memory.active_goal or params.get("resource") != step.item
            or type(quantity) is not int or not 1 <= quantity <= 50
            or type(step.threshold) is not int or step.threshold < quantity
            or attempt["origin"] != "new" or attempt["action"] != step.action
            or attempt["plan_id"] != plan.id or attempt["step_index"] != 0
            or attempt["step_sha256"] != fingerprint(asdict(step))
            or attempt["receipt"] != params.get("receipt")
            or attempt["expected_unit_number"] is not None
            or type(snapshot.tick) is not int or attempt["started_tick"] > snapshot.tick):
        return None

    factory = snapshot.factory
    actor = factory.get("craft_job_actor")
    fields = ("player_index", "unit_number", "surface_index", "force_index")
    if (type(snapshot.session_id) is not str or not 1 <= len(snapshot.session_id) <= 128
            or snapshot.session_id != memory.session_id
            or factory.get("player_bound") is not True or factory.get("player_connected") is not True
            or type(factory.get("craft_jobs_protocol")) is not int or factory["craft_jobs_protocol"] != 1
            or not isinstance(actor, dict) or actor.get("session_id") != snapshot.session_id
            or any(type(actor.get(key)) is not int or actor[key] < 1 for key in fields)):
        return None
    owner = {key: actor[key] for key in fields}
    if snapshot.world_kind not in ("mock", "fle"):
        return None
    if snapshot.world_kind == "fle" or "acceptance_runtime" in factory:
        runtime = factory["acceptance_runtime"]
        expected = dict(owner)
        expected["actor_unit"] = expected.pop("unit_number")
        if (runtime.get("session_id") != snapshot.session_id
                or any(type(runtime.get(key)) is not int or runtime[key] != value
                       for key, value in expected.items())):
            return None

    site = canonical_resource_site(factory["fair_resource_targets"][step.item], step.item)
    if (site is None or site["surface_index"] != owner["surface_index"]
            or step.item not in snapshot.nearby_resources
            or ("site" in params and canonical_resource_site(params["site"], step.item) != site)):
        return None
    planner = FactoryPlanner(None, snapshot, plan.goal)
    canonical = "factory:factory_gather:" + planner._fair_resource_identity(step.item, step.threshold)
    if plan.id not in {canonical, f"{canonical}:remainder-quantity:{quantity}"}:
        return None
    initial = {**attempt, "dispatch_phases": {}, "observation_error": None}
    return {
        "kind": _PREPARED, "schema": 1, "attempt_id": attempt["id"],
        "attempt_sha256": fingerprint(initial), "plan_sha256": fingerprint(plan.to_dict()),
        "source_revision": _source(source), "world_kind": snapshot.world_kind,
        "session_id": snapshot.session_id, "target": memory.target, "actor": owner,
        "site": site, "item": step.item, "inventory_before": step.threshold - quantity,
        "started_tick": attempt["started_tick"],
    }


def dispatch_binding(memory: CampaignMemory, snapshot: GameSnapshot, source: dict | None,
                     plan: dict, attempt: dict) -> dict | None:
    """Capture only what the fresh dispatch observation actually establishes."""
    try:
        row = _binding(memory, snapshot, source, Plan.from_dict(plan), attempt)
        if row is None or row["started_tick"] != snapshot.tick:
            return None
        before = snapshot.inventory.get(row["item"], 0)
        if type(before) is int and before == row["inventory_before"]:
            return row
    except _INVALID:
        return None
    return None


def prepare_gather(memory: CampaignMemory, snapshot: GameSnapshot, source: dict | None) -> None:
    row = dispatch_binding(memory, snapshot, source, memory.active_plan, memory.attempt)
    if row is not None:
        memory.event(**row)


def _settlement(memory, snapshot, source, progress, attempt):
    plan = Plan.from_dict(progress["plan"])
    binding = _binding(memory, snapshot, source, plan, attempt)
    if binding is None:
        return None
    starts = [row for row in memory.history if row.get("kind") == _PREPARED
              and row.get("attempt_id") == attempt["id"]]
    if set(attempt["dispatch_phases"]) != {"dispatch"}:
        return None
    dispatch = attempt["dispatch_phases"]["dispatch"]
    observed = snapshot.inventory.get(binding["item"])
    if (len(starts) != 1 or fingerprint(starts[0]) != fingerprint(binding)
            or datetime.fromisoformat(dispatch["at_utc"]) < datetime.fromisoformat(attempt["started_at_utc"])
            or dispatch["status"] != "failed"
            or dispatch["error_code"] not in {"timeout", "connection", "io", "execution", "interrupted"}
            or type(observed) is not int
            or not binding["inventory_before"] < observed < plan.steps[0].threshold
            or type(progress["tick"]) is not int
            or not binding["started_tick"] < progress["tick"] <= snapshot.tick
            or any(row["id"] == attempt["id"] for row in memory.attempt_outcomes)):
        return None
    expected = {
        "kind": _PROGRESS, "session_id": snapshot.session_id, "plan": plan.to_dict(),
        "step_index": 0, "observed_inventory": observed, "tick": progress["tick"],
        "started_tick": attempt["started_tick"], "attempt_id": attempt["id"],
    }
    if fingerprint(progress) != fingerprint(expected):
        return None
    return {
        "kind": _SETTLED, "schema": 1, "outcome": "partial_gather_reconciled",
        "attempt_id": attempt["id"], "attempt": deepcopy(attempt),
        "prepared_sha256": fingerprint(binding), "progress_sha256": fingerprint(progress),
        "finished_tick": progress["tick"], "inventory_delta": observed - binding["inventory_before"],
    }


def settle_gather(memory: CampaignMemory, snapshot: GameSnapshot, source: dict | None,
                  progress: dict) -> None:
    """Join to the still-live attempt before the normal failure checkpoint clears it."""
    try:
        pending = memory.pending
        if (pending["action"] != "factory_gather" or pending["dispatch"] not in {"prepared", "ambiguous"}
                or type(pending["polls"]) is not int or pending["polls"] < 1
                or pending["started_tick"] != progress["started_tick"]
                or progress["tick"] != snapshot.tick or memory.last_tick != snapshot.tick
                or memory.step_index != 0
                or fingerprint(progress["plan"]) != fingerprint(memory.active_plan)
                or any(row.get("kind") in (_SETTLED, _PROGRESS)
                       and row.get("attempt_id") == progress["attempt_id"] for row in memory.history)):
            return
        row = _settlement(memory, snapshot, source, progress, memory.attempt)
    except _INVALID:
        return
    if row is not None:
        progress["settlement_sha256"] = fingerprint(row)
        memory.event(**row)


def settlement_matches(memory: CampaignMemory, snapshot: GameSnapshot, source: dict | None,
                       attempt: dict, settled: dict, progress: dict) -> bool:
    """Replay against the preceding pending attempt, not just the copy in history."""
    try:
        receipt = dict(progress)
        if receipt.pop("settlement_sha256") != fingerprint(settled):
            return False
        expected = _settlement(memory, snapshot, source, receipt, attempt)
        return expected is not None and fingerprint(settled) == fingerprint(expected)
    except _INVALID:
        return False


def settled_progress(memory: CampaignMemory, snapshot: GameSnapshot, source: dict | None) -> dict | None:
    """Select at most one failed gather receipt at the pre-compilation boundary."""
    try:
        history = memory.history
        # A newer attempt or goal transition supersedes the old observation.
        # Do not search backwards for a convenient matching inventory value.
        index = max((i for i, row in enumerate(history)
                     if row.get("kind") in (_PROGRESS, _PREPARED, _SETTLED, "goal_activated")
                     or row.get("kind") == "step_verified" and row.get("action") == "factory_gather"),
                    default=-1)
        if index < 2 or history[index].get("kind") != _PROGRESS:
            return None
        progress = history[index]
        settled = history[index - 1]
        attempt_id = progress["attempt_id"]
        rows = [row["kind"] for row in history if row.get("attempt_id") == attempt_id
                and row.get("kind") in (_PREPARED, _SETTLED, _PROGRESS)]
        if (rows != [_PREPARED, _SETTLED, _PROGRESS]
                or (memory.pending or {}).get("action") == "factory_gather"
                or any((active or {}).get("id") == attempt_id for active in (
                    memory.attempt, getattr(memory, "background_attempt", None)))
                or not settlement_matches(memory, snapshot, source, settled["attempt"], settled, progress)):
            return None
        previous = progress["plan"]["id"]
        failed = history[index + 1]
        failures = memory.failures.get(previous)
        if (failed.get("kind") != "plan_failed" or failed.get("plan") != previous
                or type(failed.get("tick")) is not int or failed["tick"] != progress["tick"]
                or type(failures) is not int or failures < 1):
            return None
        return progress
    except _INVALID:
        return None


def remainder_from_progress(plan: Plan, snapshot: GameSnapshot, progress: dict | None,
                            session_id: str) -> Plan:
    """Only quantity may change from the step authenticated by settled_progress."""
    from .gather_remainder import gather_remainder_plan

    if progress is None or len(plan.steps) != 1 or plan.steps[0].action != "factory_gather":
        return plan
    previous = progress["plan"]["steps"][0]
    normalized = asdict(plan.steps[0])
    normalized["parameters"]["quantity"] = previous["parameters"]["quantity"]
    if fingerprint(normalized) != fingerprint(previous):
        return plan
    return gather_remainder_plan(plan, snapshot, [progress], session_id)


def settled_remainder_plan(plan: Plan, snapshot: GameSnapshot, memory: CampaignMemory,
                           source: dict | None) -> Plan:
    """Resolve one proposed retry identity without granting execution authority."""
    return remainder_from_progress(plan, snapshot, settled_progress(memory, snapshot, source),
                                   memory.session_id)
