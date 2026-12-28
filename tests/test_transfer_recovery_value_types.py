import copy

import pytest

import test_transfer_recovery as fixtures
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.transfer_recovery import build_recovery, check_recovery


@pytest.mark.parametrize("field,value", [
    ("inventory", 80.0), ("input", 4.0), ("products", 2839.0),
    ("queue", False), ("unit", 334.0), ("actor", 235.0),
    ("receipt", 1.0), ("receipt", True), ("job", 1.0), ("job", True),
])
def test_historical_numeric_aliases_are_rejected(tmp_path, monkeypatch, field, value):
    original = fixtures._state

    def state(tick, **kwargs):
        result = original(tick, **kwargs)
        factory = result["factory"]
        factory["receipts"] = {"prior": {"nested": [1]}}
        factory["craft_job"]["count"] = 1
        if tick == 110:
            machine = factory["entities"]["recipe:iron-plate"]
            if field == "inventory": result["inventory"]["iron-ore"] = value
            elif field == "input": machine["input"]["iron-ore"] = value
            elif field == "products": machine["products_finished"] = value
            elif field == "queue": factory["crafting_queue"] = value
            elif field == "unit": machine["unit_number"] = value
            elif field == "actor": factory["craft_job_actor"]["unit_number"] = value
            elif field == "receipt": factory["receipts"]["prior"]["nested"][0] = value
            elif field == "job": factory["craft_job"]["count"] = value
        return result

    monkeypatch.setattr(fixtures, "_state", state)
    with pytest.raises(ValueError, match="Transfer recovery"):
        fixtures._recovery_case(tmp_path)


@pytest.mark.parametrize("field,value", [
    ("inventory", 80.0), ("products", 2844.0), ("queue", False),
    ("unit", 334.0), ("unit", True), ("actor", 235.0), ("remaining", False),
    ("remaining", 0.0),
])
def test_current_numeric_aliases_leave_attempt_untouched(tmp_path, field, value):
    memory, _, current, _, plan = fixtures._recovery_case(tmp_path)
    machine = current.factory["entities"]["recipe:iron-plate"]
    if field == "inventory": current.inventory["iron-ore"] = value
    elif field == "products": machine["products_finished"] = value
    elif field == "queue": current.factory["crafting_queue"] = value
    elif field == "unit": machine["unit_number"] = value
    elif field == "actor": current.factory["craft_job_actor"]["unit_number"] = value
    elif field == "remaining": machine["input"]["iron-ore"] = value
    attempt = copy.deepcopy(memory.attempt)
    pending = copy.deepcopy(memory.pending)
    receipts = copy.deepcopy(current.factory["receipts"])
    assert check_recovery(memory, current) is None
    backend = fixtures._NoActBackend(current)
    loop = HierarchicalLoop(backend, policy="deterministic", target="iron_smelting",
                            checkpoint=str(tmp_path / "checkpoint.json"), tick_seconds=0)
    loop.memory = memory
    loop.step()
    assert memory.attempt == attempt and memory.pending == pending
    assert memory.active_plan["id"] == plan.id
    assert current.factory["receipts"] == receipts and backend.act_calls == []


def test_valid_working_and_exhausted_states(tmp_path):
    memory, run_dir, current, proof, _ = fixtures._recovery_case(tmp_path)
    assert build_recovery(memory, run_dir) == proof
    current.factory["entities"]["recipe:iron-plate"]["position"]["y"] = -4
    current.factory["entities"]["recipe:iron-plate"]["crafting_progress"] = 0.0
    assert check_recovery(memory, current) is not None
    current.factory["entities"]["recipe:iron-plate"] = fixtures._machine(
        input_amount=4, products_finished=2839, crafting=True, progress=0.5)
    assert check_recovery(memory, current) is not None


@pytest.mark.parametrize("field,value", [("receipt", True), ("receipt", 1.0),
                                          ("job", True), ("job", 1.0)])
def test_current_nested_retained_evidence_requires_same_types(tmp_path, monkeypatch, field, value):
    original = fixtures._state

    def state(tick, **kwargs):
        result = original(tick, **kwargs)
        result["factory"]["receipts"] = {"prior": {"nested": [1]}}
        result["factory"]["craft_job"]["count"] = 1
        return result

    monkeypatch.setattr(fixtures, "_state", state)
    memory, _, current, _, _ = fixtures._recovery_case(tmp_path)
    if field == "receipt":
        current.factory["receipts"]["prior"]["nested"][0] = value
    else:
        current.factory["craft_job"]["count"] = value
    assert check_recovery(memory, current) is None


@pytest.mark.parametrize("field,value", [("inventory", 80.0), ("input", 5.0),
                                          ("products", 2838.0), ("unit", 334.0)])
def test_invalid_baseline_counts_and_identity_cannot_build(tmp_path, monkeypatch, field, value):
    original = fixtures._state

    def state(tick, **kwargs):
        result = original(tick, **kwargs)
        if tick == 100:
            machine = result["factory"]["entities"]["recipe:iron-plate"]
            if field == "inventory": result["inventory"]["iron-ore"] = value
            elif field == "input": machine["input"]["iron-ore"] = value
            elif field == "products": machine["products_finished"] = value
            else: machine["unit_number"] = value
        return result

    monkeypatch.setattr(fixtures, "_state", state)
    with pytest.raises(ValueError, match="Transfer recovery"):
        fixtures._recovery_case(tmp_path)
