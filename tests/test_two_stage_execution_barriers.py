"""Fresh execution barriers hold durable two-stage replies across restarts."""
from copy import deepcopy
import sys

import pytest

from jev_factorio.memory import CampaignMemory
from jev_factorio.two_stage_controller import pending
from jev_factorio.two_stage_decision import native_digest
from test_two_stage_controller import LiveClient, campaign


def barrier_on_fresh_observation(loop, monkeypatch, phase):
    """Raise the real barrier predicate only at the protocol's fresh observation."""
    original = loop._execution_barrier
    observations = []

    def barrier(snapshot):
        caller = sys._getframe(1)
        if (caller.f_code.co_name == "fresh"
                and caller.f_globals.get("__name__") == "jev_factorio.two_stage_controller"
                and loop.memory.two_stage_decision["phase"] == phase):
            observations.append(snapshot)
            assert not original(snapshot)
            return True
        return original(snapshot)

    monkeypatch.setattr(loop, "_execution_barrier", barrier)
    return observations


@pytest.mark.parametrize("phase,first_calls,resume_calls", [
    ("assessment_received", 1, 1),
    ("choice_received", 2, 0),
])
def test_fresh_barrier_preserves_received_reply_and_outer_attempt(
        tmp_path, monkeypatch, phase, first_calls, resume_calls):
    client = LiveClient()
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    original_save = loop._save
    received = []

    def save_receipt():
        original_save()
        record = loop.memory.two_stage_decision
        if record and record["phase"] == phase:
            received.append(deepcopy(CampaignMemory.load(
                checkpoint, backend.session_id, "bootstrap_mining")))

    monkeypatch.setattr(loop, "_save", save_receipt)
    observations = barrier_on_fresh_observation(loop, monkeypatch, phase)
    with pytest.raises(ValueError, match="Native execution barrier during two-stage selection"):
        loop.step()
    assert len(observations) == 1
    assert len(received) == 1
    assert len(client.calls) == first_calls
    assert backend.actions == []

    saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    record = saved.two_stage_decision
    attempt = saved.blocked_recovery["attempts"][-1]
    assert record == received[0].two_stage_decision
    assert attempt == received[0].blocked_recovery["attempts"][-1]
    assert record["phase"] == phase and record["outcome"] is None
    assert record["assessment"] is not None
    assert (record["choice"] is not None) == (phase == "choice_received")
    assert attempt["outcome"] == "pending"
    assert pending(loop)
    assert native_digest(observations[0], record["prepared"]["context"].get(
        "native_freshness_projection")) == record["binding"]["native_sha256"]

    held_client = LiveClient()
    held, _, _ = campaign(tmp_path, monkeypatch, client=held_client,
                          backend=backend, resume=True)
    held_observations = barrier_on_fresh_observation(held, monkeypatch, phase)
    with pytest.raises(ValueError, match="Native execution barrier during two-stage selection"):
        held.step()
    assert len(held_observations) == 1
    assert native_digest(held_observations[0], record["prepared"]["context"].get(
        "native_freshness_projection")) == record["binding"]["native_sha256"]
    assert held_client.calls == [] and backend.actions == []
    assert pending(held)
    held_saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    assert held_saved.two_stage_decision == record
    assert held_saved.blocked_recovery["attempts"][-1] == attempt

    resumed_client = LiveClient()
    resumed, _, _ = campaign(tmp_path, monkeypatch, client=resumed_client,
                             backend=backend, resume=True)
    resumed.step()
    assert len(resumed_client.calls) == resume_calls
    assert backend.actions == ["walk_to_coal"]
    final = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    assert final.two_stage_decision["assessment"] == record["assessment"]
    if phase == "choice_received":
        assert final.two_stage_decision["choice"] == record["choice"]
    assert final.two_stage_decision["outcome"] == "selected"
    assert final.blocked_recovery["attempts"][-1]["outcome"] == "selected"
