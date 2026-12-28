"""Durable phase commits survive uncertainty in the following audit append."""
from copy import deepcopy
import errno

import pytest

from jev_factorio.causal_trace import CausalTrace, TraceStorageError
from jev_factorio.memory import CampaignMemory
from jev_factorio.research_log import ResearchLogError
from jev_factorio.two_stage_decision import digest
from test_two_stage_controller import LiveClient, campaign


class LocalSink:
    def __init__(self, fail_phase=None, error=None):
        self.events = []
        self.fail_phase = fail_phase
        self.error = error

    def emit(self, event_type, payload):
        self.events.append((event_type, deepcopy(payload)))
        if event_type == "two_stage_phase" and payload["phase"] == self.fail_phase:
            raise self.error


def phases(client):
    return [state["decision_phase"]["phase"] for state, _ in client.calls]


def load(checkpoint, backend):
    return CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")


@pytest.mark.parametrize("phase,initial,resumed", [
    ("assessment_pending", [], []),
    ("assessment_received", ["assessment"], ["choice"]),
    ("choice_pending", ["assessment"], []),
    ("choice_received", ["assessment", "choice"], []),
])
@pytest.mark.parametrize("error,expected,message", [
    (OSError(errno.ENOSPC, "full"), TraceStorageError, "Causal storage exhausted"),
    (RuntimeError("sink failed"), ResearchLogError, "Causal event persistence failed"),
])
def test_phase_save_precedes_uncertain_audit_append(
        tmp_path, monkeypatch, phase, initial, resumed, error, expected, message):
    client = LiveClient()
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    sink = LocalSink(phase, error)
    trace = loop._trace = CausalTrace(sink, "hierarchical", client)

    with pytest.raises(expected, match=message) as failure:
        loop.step()
    assert type(failure.value) is expected
    assert trace._failed
    assert phases(client) == initial
    assert backend.actions == []
    saved = load(checkpoint, backend)
    record = deepcopy(saved.two_stage_decision)
    attempts = deepcopy(saved.blocked_recovery["attempts"])
    assert record["phase"] == phase and record["outcome"] is None
    assert (record["assessment"] is not None) == (phase != "assessment_pending")
    assert (record["choice"] is not None) == (phase == "choice_received")
    assert attempts[-1]["outcome"] == "pending"
    assert saved.failures == {"old-plan": 2}
    assert saved.history[0] == {"kind": "retained", "marker": "original history"}
    failed_events = [payload for kind, payload in sink.events
                     if kind == "two_stage_phase" and payload["phase"] == phase]
    assert len(failed_events) == 1
    assert failed_events[0]["record_sha256"] == digest(record)
    events_before = deepcopy(sink.events)
    checkpoint_before = checkpoint.read_bytes()
    with pytest.raises(ResearchLogError, match="Causal trace has failed"):
        loop.step()
    assert sink.events == events_before and checkpoint.read_bytes() == checkpoint_before
    assert phases(client) == initial and backend.actions == []

    next_client = LiveClient()
    restarted, _, _ = campaign(tmp_path, monkeypatch, client=next_client,
                                backend=backend, resume=True)
    restarted._trace = CausalTrace(LocalSink(), "hierarchical", next_client)
    restarted.step()
    after = load(checkpoint, backend)
    assert phases(next_client) == resumed
    assert after.failures == saved.failures
    assert after.history[:len(saved.history)] == saved.history
    assert after.blocked_recovery["attempts"][:-1] == attempts[:-1]
    assert (after.blocked_recovery["attempts"][-1]["decision_input_sha256"]
            == attempts[-1]["decision_input_sha256"])
    if phase.endswith("_pending"):
        assert after.two_stage_decision["phase"] == phase
        assert after.blocked_recovery["attempts"][-1]["outcome"] == "provider_blocked"
        assert backend.actions == []
    else:
        assert after.two_stage_decision["assessment"] == record["assessment"]
        if phase == "choice_received":
            assert after.two_stage_decision["choice"] == record["choice"]
        assert after.two_stage_decision["outcome"] == "selected"
        assert after.blocked_recovery["attempts"][-1]["outcome"] == "selected"
        assert backend.actions == ["walk_to_coal"]

    control_path = tmp_path / "control"
    control_path.mkdir()
    control_client = LiveClient()
    control, control_backend, control_checkpoint = campaign(
        control_path, monkeypatch, client=control_client)
    control._trace = CausalTrace(LocalSink(), "hierarchical", control_client)
    control.step()
    control_saved = load(control_checkpoint, control_backend)
    assert phases(control_client) == ["assessment", "choice"]
    assert control_backend.actions == ["walk_to_coal"]
    assert control_saved.two_stage_decision["outcome"] == "selected"
    assert control_saved.failures == after.failures
    if not phase.endswith("_pending"):
        assert backend.actions == control_backend.actions
        assert after.two_stage_decision["choice"] == control_saved.two_stage_decision["choice"]
