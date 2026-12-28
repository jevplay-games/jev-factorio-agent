"""Offline reconciliation of low-boiler-fuel waits."""
from copy import deepcopy

import pytest

from jev_factorio.memory import CampaignMemory
from jev_factorio.skills import Plan
from test_factory import machine
from test_ready_work import pending_loop, production_state


def low_boiler_loop(fuel, dispatch):
    data, state = production_state()
    # Avoid the mock backend's synthetic clock-advance dispatch during polling.
    state.world_kind = "offline"
    state.factory["entities"]["utility:boiler"] = machine("boiler", fuel={"coal": fuel})
    return pending_loop(state, data, dispatch=dispatch), state


@pytest.mark.parametrize("fuel", [0, 4])
@pytest.mark.parametrize("dispatch", ["prepared", "ambiguous"])
@pytest.mark.parametrize("restore", [False, True])
def test_unacknowledged_wait_survives_low_fuel_polling(fuel, dispatch, restore, tmp_path, monkeypatch):
    loop, state = low_boiler_loop(fuel, dispatch)
    original_plan = deepcopy(loop.memory.active_plan)
    original_attempt = deepcopy(loop.memory.attempt)
    if restore:
        path = tmp_path / "checkpoint.json"
        loop.memory.save(path)
        loop.memory = CampaignMemory.load(path, state.session_id, loop.target)
        assert Plan.from_dict(loop.memory.active_plan) == Plan.from_dict(original_plan)
        original_plan = deepcopy(loop.memory.active_plan)

    def unexpected(*args, **kwargs):
        pytest.fail("Polling must not select work or dispatch an action")

    monkeypatch.setattr(loop, "_work_candidates", unexpected)
    monkeypatch.setattr(loop.backend, "act", unexpected)
    for polls in (1, 2):
        result = loop._verify_pending(state)
        assert result["action"] == "observe" and not result["verified"]
        assert loop.memory.active_plan == original_plan
        assert loop.memory.pending["dispatch"] == dispatch
        assert loop.memory.pending["polls"] == polls
        assert loop.memory.attempt == original_attempt
        assert loop.memory.attempt_outcomes == []
        assert not any(event["kind"] in {"maintenance_required", "step_verified", "passive_wait_yielded"}
                       for event in loop.memory.history)


@pytest.mark.parametrize("fuel", [0, 4])
def test_returned_wait_replans_for_boiler_with_unverified_outcome(fuel):
    loop, state = low_boiler_loop(fuel, "returned")
    identity = loop.memory.attempt["id"]
    result = loop._verify_pending(state)
    assert result["action"] == "observe" and not result["verified"]
    assert loop.memory.pending is None and loop.memory.active_plan is None
    assert loop.memory.attempt is None
    assert loop.memory.attempt_outcomes[-1]["id"] == identity
    assert loop.memory.attempt_outcomes[-1]["outcome"] == "wait_replanned"
    assert any(event["kind"] == "maintenance_required" for event in loop.memory.history)


@pytest.mark.parametrize("dispatch", ["prepared", "ambiguous", "returned"])
def test_observed_postcondition_precedes_low_fuel_maintenance(dispatch):
    loop, state = low_boiler_loop(0, dispatch)
    identity = loop.memory.attempt["id"]
    state.factory["entities"]["recipe:iron-plate"]["output"]["iron-plate"] = 10
    result = loop._verify_pending(state)
    assert result["verified"] and result["action"] == "verify"
    assert loop.memory.attempt_outcomes[-1]["id"] == identity
    assert loop.memory.attempt_outcomes[-1]["outcome"] == "verified"
    assert not any(event["kind"] == "maintenance_required" for event in loop.memory.history)


@pytest.mark.parametrize("dispatch", ["prepared", "ambiguous"])
def test_unacknowledged_wait_keeps_existing_timeout_handling(dispatch):
    loop, state = low_boiler_loop(0, dispatch)
    identity = loop.memory.attempt["id"]
    loop.memory.pending["polls"] = loop.max_pending_polls - 1
    result = loop._verify_pending(state)
    assert not result["verified"]
    assert loop.memory.attempt_outcomes[-1]["id"] == identity
    assert loop.memory.attempt_outcomes[-1]["outcome"] == "wait_expired"
    assert loop.memory.pending is None and loop.memory.active_plan is None
    assert not any(event["kind"] == "maintenance_required" for event in loop.memory.history)
