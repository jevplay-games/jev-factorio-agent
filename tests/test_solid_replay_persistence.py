"""The prepared solid-route replay allowance crosses a checkpoint boundary."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes
from jev_factorio.memory import load_checkpoint
from solid_routes_fixtures import ROUTE, row
from test_solid_route_integration import Backend, controller


@pytest.fixture
def prepared_route(tmp_path):
    backend = Backend()
    initial_inventory = backend.state.inventory.copy()
    backend.prepared_once = True
    loop = controller(backend, tmp_path)
    prior_failures = {"earlier-project": 2, "another-project": 1}
    loop.memory.failures.update(prior_failures)

    assert not loop.step()["verified"]
    saved = load_checkpoint(backend.checkpoint, backend.state.session_id, "rocket_launch")
    assert saved.pending["dispatch"] == "ambiguous"
    assert saved.pending["polls"] == 0
    assert saved.failures == prior_failures
    assert not saved.attempt_outcomes
    parameters = saved.active_plan["steps"][0]["parameters"]
    assert backend.calls == [(solid_routes.COMMAND, parameters)]
    assert saved.attempt["receipt"] == parameters["receipt"]
    assert row(backend.state)["pending"] == {
        "part": parameters["part"],
        "receipt": parameters["receipt"],
        "phase": "prepared",
    }
    assert row(backend.state)["parts"] == {}
    assert backend.state.inventory == initial_inventory
    return backend, saved


def assert_retained(memory, initial, polls):
    assert memory.pending == {**initial.pending, "polls": polls}
    assert memory.active_plan == initial.active_plan
    assert memory.attempt["id"] == initial.attempt["id"]
    assert memory.attempt["receipt"] == initial.attempt["receipt"]
    assert memory.failures == initial.failures
    assert memory.attempt_outcomes == initial.attempt_outcomes


def assert_verified_replay(backend, resumed, initial):
    parameters = initial.active_plan["steps"][0]["parameters"]
    part, receipt = parameters["part"], parameters["receipt"]
    inventory_after_payment = backend.state.inventory.copy()
    inventory_after_payment["inserter"] -= 1

    def check_published_allowance():
        saved = load_checkpoint(backend.checkpoint, backend.state.session_id, "rocket_launch")
        assert_retained(saved, initial, polls=1)

    backend.post_dispatch = check_published_allowance
    assert resumed.step()["verified"]
    assert backend.calls == [(solid_routes.COMMAND, parameters)] * 2
    assert backend.state.inventory == inventory_after_payment
    native = row(backend.state)
    assert native["pending"] == {}
    assert set(native["parts"]) == {part}
    assert native["parts"][part]["receipt"] == receipt
    assert native["parts"][part]["paid"] == 1

    saved = load_checkpoint(backend.checkpoint, backend.state.session_id, "rocket_launch")
    assert saved.pending is None and saved.attempt is None
    assert saved.failures == initial.failures
    assert saved.solid_commitments[ROUTE]["parts"] == native["parts"]
    outcome, = saved.attempt_outcomes
    assert outcome["id"] == initial.attempt["id"]
    assert outcome["receipt"] == receipt
    assert outcome["outcome"] == "verified"


def test_prepared_replay_publishes_allowance_and_debits_once(tmp_path, prepared_route):
    backend, initial = prepared_route
    assert_verified_replay(backend, controller(backend, tmp_path, resume=True), initial)


@pytest.mark.parametrize("published", [False, True], ids=["before-save", "after-save"])
def test_replay_allowance_save_fault_is_fail_stop(
    tmp_path, monkeypatch, prepared_route, published
):
    backend, initial = prepared_route
    recovering = controller(backend, tmp_path, resume=True)
    calls = deepcopy(backend.calls)
    inventory = backend.state.inventory.copy()
    journal = deepcopy(row(backend.state)["pending"])
    real_save = recovering.memory_type.save
    primary = OSError("replay allowance save interrupted")
    fault_polls = []

    def interrupt_replay_save(memory, path):
        pending = memory.pending or {}
        if (memory is recovering.memory
                and pending.get("action") == solid_routes.COMMAND
                and pending.get("dispatch") == initial.pending["dispatch"]
                and pending.get("polls") == 1
                and memory.attempt["id"] == initial.attempt["id"]):
            fault_polls.append(pending["polls"])
            if published:
                real_save(memory, path)
            raise primary
        return real_save(memory, path)

    with monkeypatch.context() as patch:
        patch.setattr(recovering.memory_type, "save", interrupt_replay_save)
        with pytest.raises(OSError) as caught:
            recovering.step()
    assert caught.value is primary
    assert fault_polls == [1]
    assert_retained(recovering.memory, initial, polls=1)
    assert backend.calls == calls
    assert backend.state.inventory == inventory
    assert row(backend.state)["pending"] == journal
    assert row(backend.state)["parts"] == {}

    checkpoint_after_fault = backend.checkpoint.read_bytes()
    observations = backend.observations
    with pytest.raises(RuntimeError, match="Checkpoint persistence failed"):
        recovering.step()
    assert backend.observations == observations
    assert backend.checkpoint.read_bytes() == checkpoint_after_fault
    assert backend.calls == calls
    assert backend.state.inventory == inventory

    fresh = controller(backend, tmp_path, resume=True)
    fresh._observe()
    assert_retained(fresh.memory, initial, polls=int(published))
    if not published:
        assert_verified_replay(backend, fresh, initial)
        return

    # Native preparation alone must not restore an allowance already on disk.
    previous_polls = 1
    for _ in range(3):
        fresh = controller(backend, tmp_path, resume=True)
        assert not fresh.step()["verified"]
        saved = load_checkpoint(backend.checkpoint, backend.state.session_id, "rocket_launch")
        assert saved.pending["polls"] >= previous_polls
        previous_polls = saved.pending["polls"]
        assert_retained(saved, initial, polls=previous_polls)
        assert backend.calls == calls
        assert backend.state.inventory == inventory
        assert row(backend.state)["pending"] == journal
        assert row(backend.state)["parts"] == {}
