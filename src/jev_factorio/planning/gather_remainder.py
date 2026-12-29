"""Resolve the failure-budget identity of a gather after partial progress."""
from dataclasses import replace

from ..skills import Plan
from ..state import GameSnapshot


def gather_remainder_plan(plan: Plan, snapshot: GameSnapshot, history: list[dict],
                          session_id: str) -> Plan:
    if len(plan.steps) != 1 or plan.steps[0].action != "factory_gather":
        return plan
    step = plan.steps[0]
    requested = (step.parameters or {}).get("quantity")
    observed = snapshot.inventory.get(step.item)
    if (type(requested) is not int or requested <= 0
            or type(observed) is not int or observed < 0
            or requested != step.threshold - observed):
        return plan
    for receipt in reversed(history):
        if receipt.get("kind") != "gather_partial_progress":
            continue
        try:
            original = Plan.from_dict(receipt["plan"])
            previous = original.steps[0]
            quantity = (previous.parameters or {}).get("quantity")
            valid = (
                receipt.get("session_id") == snapshot.session_id == session_id
                and len(original.steps) == 1 and type(receipt.get("step_index")) is int
                and receipt["step_index"] == 0
                and type(receipt.get("tick")) is int
                and type(receipt.get("started_tick")) is int
                and 0 <= receipt["started_tick"] <= receipt["tick"] <= snapshot.tick
                and isinstance(receipt.get("attempt_id"), str) and bool(receipt["attempt_id"])
                and type(receipt.get("observed_inventory")) is int
                and receipt["observed_inventory"] == observed
                and original.goal == plan.goal
                and previous.action == step.action and previous.effect == step.effect == "inventory"
                and previous.item == step.item
                and previous.threshold == step.threshold
                and type(quantity) is int and requested < quantity
                and 0 <= previous.threshold - quantity < observed < previous.threshold
                and (previous.parameters or {}).get("resource") == step.item
                and original.id in {plan.id, f"{plan.id}:remainder-quantity:{quantity}"}
            )
        except (KeyError, TypeError, ValueError, AttributeError, IndexError):
            continue
        if valid:
            return replace(plan, id=f"{plan.id}:remainder-quantity:{requested}")
    return plan
