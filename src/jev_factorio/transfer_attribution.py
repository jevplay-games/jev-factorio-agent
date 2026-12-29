"""Receipt evidence for ordinary factory transfer failures, not retry permission.

The obligation is direction, role, machine unit and item. Quantities describe
progress; attempt IDs, ticks and receipt keys identify evidence, not new work.
A failure number is an ordinal in the original plan counter. Gaps are charges
without proof, including legacy failures; never infer them from recent history.
"""
from copy import deepcopy
from dataclasses import asdict

from .telemetry import fingerprint, validate_transfer_preflight_context


_RECONCILED = ("partial_transfer_reconciled", "zero_effect_transfer_reconciled")
_SETTLED = (*_RECONCILED, "verified")


def receipt_in_use(memory, step, *, before_dispatch=None) -> bool:
    """A proposed preflight key is reusable; a native settlement is not.

    Only before dispatch does a visible receipt alone prove a collision. While
    pending it may belong to this attempt, so check prior settlements only.
    """
    if step.action not in {"factory_insert", "factory_extract"} or step.effect != "transfer":
        return False
    key = step.parameters["receipt"]
    return (before_dispatch is not None and key in before_dispatch.factory.get("receipts", {})
            or any(row["request"]["receipt"] == key for row in memory.transfer_failure_attribution or ())
            or any(row["receipt"] == key and row["outcome"] in _SETTLED for row in memory.attempt_outcomes)
            or any(row.get("receipt") == key and row.get("kind") in _RECONCILED for row in memory.history))


def _ordinary(request: dict) -> bool:
    return (request["step_index"] == 0
            and request["plan_id"] == f"factory:{request['action']}:{request['role']}")


def _source(snapshot, request: dict):
    inventory = (snapshot.inventory if request["direction"] == "insert" else
                 snapshot.factory["entities"][request["role"]].get("output"))
    return inventory.get(request["item"]) if isinstance(inventory, dict) else None


def _costs(request: dict) -> dict:
    return {request["item"]: request["quantity"]} if request["direction"] == "insert" else {}


def _matches_step(request: dict, step: dict) -> bool:
    return (type(step) is dict and fingerprint(step) == request["step_sha256"]
            and step["action"] == request["action"] and step["effect"] == "transfer"
            and step["costs"] == _costs(request)
            and step["parameters"] == {k: request[k] for k in ("role", "item", "quantity", "receipt")})


def scoped_failure_count(memory, plan, snapshot, original: int) -> int:
    """Keep every unattributed charge; discount only proven unrelated transfers."""
    try:
        if (original <= 0 or not memory.transfer_failure_attribution
                or len(plan.steps) != 1 or snapshot.session_id != memory.session_id
                or memory.failures.get(plan.id, 0) != original):
            return original
        step = plan.steps[0]
        if step.action not in {"factory_insert", "factory_extract"} or step.effect != "transfer":
            return original
        role = step.parameters["role"]
        item = step.parameters["item"]
        quantity = step.parameters["quantity"]
        if plan.id != f"factory:{step.action}:{role}":
            return original
        unit = snapshot.factory["entities"][role]["unit_number"]
        if type(unit) is not int or unit <= 0 or type(quantity) is not int or quantity <= 0:
            return original
        direction = "insert" if step.action == "factory_insert" else "extract"
        source = _source(snapshot, {"direction": direction, "role": role, "item": item})
        if type(source) is not int or source < quantity:
            return original
        validate_transfer_attribution(memory)
        mismatches = sum(
            1 for row in memory.transfer_failure_attribution
            if row["request"]["plan_id"] == plan.id
            and (row["request"]["item"] != item or row["request"]["machine_unit_number"] != unit)
        )
        return original - mismatches
    except (KeyError, AttributeError, TypeError, ValueError):
        return original


def discounted_transfer_admission(memory, plan, snapshot, original) -> dict | None:
    """Bind a discounted failure count to an authenticated ordinary transfer."""
    try:
        if (type(original) is not int or original <= 0
                or len(plan.steps) != 1 or snapshot.session_id != memory.session_id):
            return None
        step = plan.steps[0]
        if (step.action not in {"factory_insert", "factory_extract"}
                or step.effect != "transfer"):
            return None
        parameters = step.parameters or {}
        role, item, quantity = (parameters.get("role"), parameters.get("item"),
                                parameters.get("quantity"))
        if (not isinstance(role, str) or not role or not isinstance(item, str) or not item
                or type(quantity) is not int or quantity < 1
                or plan.id != f"factory:{step.action}:{role}"):
            return None
        direction = "insert" if step.action == "factory_insert" else "extract"
        request = {"direction": direction, "role": role, "item": item}
        source_quantity = _source(snapshot, request)
        machine = snapshot.factory["entities"][role]
        runtime = snapshot.factory.get("acceptance_runtime")
        if (type(source_quantity) is not int or source_quantity < quantity
                or type(machine.get("unit_number")) is not int or machine["unit_number"] < 1
                or type(runtime) is not dict
                or type(runtime.get("schema")) is not int or runtime["schema"] != 1
                or runtime.get("session_id") != snapshot.session_id
                or snapshot.factory.get("player_bound") is not True
                or any(type(runtime.get(key)) is not int or runtime[key] < 1
                       for key in ("actor_unit", "player_index", "surface_index", "force_index"))):
            return None
        effective = scoped_failure_count(memory, plan, snapshot, original)
        if effective >= original:
            return None
        return {
            "plan_sha256": fingerprint(plan.to_dict()), "session_id": snapshot.session_id,
            "source_quantity": source_quantity, "item": item, "role": role,
            "action": step.action, "direction": direction,
            "machine_unit_number": machine["unit_number"], "actor_unit": runtime["actor_unit"],
            "player_index": runtime["player_index"], "surface_index": runtime["surface_index"],
            "force_index": runtime["force_index"], "effective_count": effective,
        }
    except (KeyError, AttributeError, TypeError, ValueError):
        return None


def retained_admission_matches(memory, plan, snapshot, fresh, original) -> bool:
    """Require the newest committed admission to still match both observations."""
    if len(plan.steps) != 1:
        return True
    step = plan.steps[0]
    if (step.action not in {"factory_insert", "factory_extract"} or step.effect != "transfer"
            or plan.id != f"factory:{step.action}:{step.parameters.get('role')}"):
        return True
    latest = next((e for e in reversed(memory.history) if e.get("kind") == "plan_committed"), {})
    witness = latest.get("transfer_admission") if latest.get("plan") == plan.id else None
    if witness is None:
        return original < 2
    old_binding = discounted_transfer_admission(memory, plan, snapshot, original)
    fresh_binding = discounted_transfer_admission(memory, plan, fresh, original)
    return (type(witness) is dict and old_binding is not None and fresh_binding is not None
            and old_binding["effective_count"] < 2 and fresh_binding["effective_count"] < 2
            and fingerprint(witness) == fingerprint(old_binding) == fingerprint(fresh_binding))


def capture_transfer_source(memory, snapshot, plan, request: dict) -> None:
    """Persist with the transfer RPC phase, before the native call starts."""
    if not _ordinary(request) or len(plan.steps) != 1 or plan.steps[0].effect != "transfer":
        return
    before = _source(snapshot, request)
    receipts = snapshot.factory.get("receipts")
    if (type(before) is int and before >= request["quantity"]
            and isinstance(receipts, dict) and request["receipt"] not in receipts
            and plan.steps[0].costs == memory.reservations.get(plan.id) == _costs(request)):
        memory.attempt["transfer_source"] = {"request": deepcopy(request), "quantity": before}


def validate_transfer_source(attempt: dict) -> None:
    source = attempt["transfer_source"]
    if type(source) is not dict or set(source) != {"request", "quantity"}:
        raise ValueError("Invalid transfer source")
    request = source["request"]
    validate_transfer_preflight_context(request)
    rpc = attempt["dispatch_phases"].get("transfer_rpc")
    if (not _ordinary(request) or attempt["origin"] != "new" or not rpc
            or ("proof" in rpc and rpc["proof"]["request"] != request)
            or request["attempt_id"] != attempt["id"]
            or request["machine_unit_number"] != attempt["expected_unit_number"]
            or request["observed_tick"] != attempt["started_tick"]
            or any(request[k] != attempt[k] for k in (
                "action", "plan_id", "step_index", "step_sha256", "started_tick", "receipt"))
            or type(source["quantity"]) is not int or source["quantity"] < request["quantity"]):
        raise ValueError("Transfer source does not match its attempt")


def record_transfer_failure(memory, snapshot, step, current: dict | None, paid: int) -> None:
    """Called only for a reconciled partial/zero receipt, in the failure save."""
    attempt = memory.attempt
    source = attempt.get("transfer_source")
    if not source or not current or "transfer_rpc" not in attempt["dispatch_phases"]:
        return
    request = source["request"]
    if (current != {**request, "observed_tick": snapshot.tick}
            or memory.reservations.get(request["plan_id"]) != _costs(request)):
        return
    after = _source(snapshot, request)
    receipt = snapshot.factory["receipts"][request["receipt"]]
    if (type(after) is not int or source["quantity"] - paid != after
            or not _matches_receipt(request, receipt, snapshot.tick) or receipt["quantity"] != paid):
        return
    rows = memory.transfer_failure_attribution or []
    if any(row["request"]["receipt"] == request["receipt"] for row in rows):
        return  # An ambiguous duplicate can never justify scoping another charge.
    rows.append({
        "failure_number": memory.failures.get(request["plan_id"], 0) + 1,
        "request": deepcopy(request), "step": asdict(step), "native_receipt": deepcopy(receipt),
        "source_before": source["quantity"], "source_after": after,
        "remaining_quantity": request["quantity"] - paid, "finished_tick": snapshot.tick,
    })
    memory.transfer_failure_attribution = rows


def _matches_receipt(request: dict, receipt: dict, finished: int) -> bool:
    return (type(receipt) is dict
            and set(receipt) == {"role", "item", "extracting", "unit_number", "quantity", "tick"}
            and receipt["role"] == request["role"] and receipt["item"] == request["item"]
            and receipt["extracting"] is (request["direction"] == "extract")
            and type(receipt["unit_number"]) is int
            and receipt["unit_number"] == request["machine_unit_number"]
            and type(receipt["quantity"]) is int and 0 <= receipt["quantity"] < request["quantity"]
            and type(receipt["tick"]) is int and request["observed_tick"] <= receipt["tick"] <= finished)


def validate_transfer_attribution(memory) -> None:
    for attempt in [memory.attempt, *memory.attempt_outcomes]:
        if attempt and "transfer_source" in attempt:
            request = attempt["transfer_source"]["request"]
            if request["session_id"] != memory.session_id:
                raise ValueError("Transfer source session mismatch")
            if attempt is memory.attempt:
                steps = memory.active_plan["steps"]
                if len(steps) != 1 or not _matches_step(request, steps[0]):
                    raise ValueError("Transfer source does not match the pending step")
    rows = memory.transfer_failure_attribution
    if rows is None:
        return
    if type(rows) is not list or not rows:
        raise ValueError("Invalid transfer failure attribution")
    attempts = {memory.attempt["id"]} if memory.attempt else set()
    receipts, ordinals = set(), {}
    for row in rows:
        if type(row) is not dict or set(row) != {
            "failure_number", "request", "step", "native_receipt", "source_before",
            "source_after", "remaining_quantity", "finished_tick",
        }:
            raise ValueError("Invalid transfer failure fields")
        request, receipt, step = row["request"], row["native_receipt"], row["step"]
        validate_transfer_preflight_context(request)
        key, number, finished = request["plan_id"], row["failure_number"], row["finished_tick"]
        if (not _ordinary(request) or request["session_id"] != memory.session_id
                or request["observed_tick"] != request["started_tick"]
                or request["attempt_id"] in attempts or request["receipt"] in receipts
                or type(number) is not int or not ordinals.get(key, 0) < number <= memory.failures.get(key, 0)
                or type(finished) is not int or finished > memory.last_tick
                or not _matches_receipt(request, receipt, finished)
                or not _matches_step(request, step)):
            raise ValueError("Unbound transfer failure")
        paid = receipt["quantity"]
        if (any(type(row[k]) is not int for k in ("source_before", "source_after", "remaining_quantity"))
                or row["source_before"] < request["quantity"]
                or row["source_before"] - paid != row["source_after"]
                or request["quantity"] - paid != row["remaining_quantity"]):
            raise ValueError("Invalid transfer failure remainder")
        # Either diagnostic window can roll off. A retained settlement binds both
        # identifiers; a preflight rejection only proposed a receipt, never issued it.
        expected = "partial_transfer_reconciled" if paid else "zero_effect_transfer_reconciled"
        for outcome in memory.attempt_outcomes:
            if outcome["id"] != request["attempt_id"]:
                if (outcome["receipt"] == request["receipt"]
                        and outcome["outcome"] in _SETTLED):
                    raise ValueError("Transfer receipt belongs to another attempt")
                continue
            if (outcome["outcome"] != expected or outcome["finished_tick"] != finished
                    or "transfer_rpc" not in outcome["dispatch_phases"]
                    or outcome.get("transfer_source") != {"request": request, "quantity": row["source_before"]}):
                raise ValueError("Transfer failure contradicts attempt outcome")
        for event in memory.history:
            if (event.get("kind") in _RECONCILED
                    and (event.get("attempt_id") == request["attempt_id"]
                         or event.get("receipt") == request["receipt"])):
                evidence = {
                    "attempt_id": request["attempt_id"],
                    "kind": expected, "plan": key, "step_index": 0, "receipt": request["receipt"],
                    "requested_quantity": request["quantity"], "transferred_quantity": paid,
                    "receipt_tick": receipt["tick"], "tick": finished,
                }
                if any(type(event.get(k)) is not type(v) or event[k] != v for k, v in evidence.items()):
                    raise ValueError("Transfer failure contradicts reconciliation history")
        attempts.add(request["attempt_id"])
        receipts.add(request["receipt"])
        ordinals[key] = number
