"""Precision remains bound across actual durable controller resumes."""
from copy import deepcopy
import json

import pytest

from jev_factorio.memory import CampaignMemory
from jev_factorio.two_stage_decision import digest, encoded
from test_two_stage_controller import LiveClient, campaign


class PowerLoss(BaseException):
    pass


def checkpoint_at(tmp_path, monkeypatch, phase, quantum, client=None):
    client = client or LiveClient()
    client.answer_quantum = quantum
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    save = loop._save

    def crash():
        save()
        record = loop.memory.two_stage_decision
        if record and record["phase"] == phase:
            raise PowerLoss()

    monkeypatch.setattr(loop, "_save", crash)
    with pytest.raises(PowerLoss):
        loop.step()
    assert not backend.actions
    return backend, checkpoint, deepcopy(loop.memory.two_stage_decision)


@pytest.mark.parametrize("saved,current", [(0, .01), (.01, 0)])
def test_resume_all_rejected_settles_without_matching_precision(
        tmp_path, monkeypatch, saved, current):
    class RejectingClient(LiveClient):
        def evaluate(self, state, questions):
            result = super().evaluate(state, questions)
            for key, answer in result.items():
                if key.endswith("/needs_observation"):
                    answer["noul"] = .8
            return result

    backend, checkpoint, original = checkpoint_at(
        tmp_path, monkeypatch, "assessment_received", saved, RejectingClient())
    client = LiveClient()
    client.answer_quantum = current
    loop, _, _ = campaign(tmp_path, monkeypatch, client=client, backend=backend, resume=True)
    loop.step()
    record = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining").two_stage_decision
    assert record["phase"] == "settled"
    assert record["outcome"] == "all_candidates_rejected"
    assert record["assessment"] == json.loads(encoded(original["assessment"]))
    assert client.calls == [] and backend.actions == []


@pytest.mark.parametrize("phase", ["assessment_ready", "choice_ready"])
@pytest.mark.parametrize("saved,current", [(0, .01), (.01, 0)])
def test_stale_ready_checkpoint_settles_without_matching_precision(
        tmp_path, monkeypatch, phase, saved, current):
    backend, checkpoint, original = checkpoint_at(tmp_path, monkeypatch, phase, saved)
    backend.inv["iron-ore"] = 3
    client = LiveClient()
    client.answer_quantum = current
    loop, _, _ = campaign(tmp_path, monkeypatch, client=client, backend=backend, resume=True)
    loop.step()
    record = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining").two_stage_decision
    assert record["phase"] == "settled"
    assert record["outcome"] == "stale_evidence"
    assert record["assessment"] == json.loads(encoded(original["assessment"]))
    assert client.calls == [] and backend.actions == []


@pytest.mark.parametrize("phase,calls", [("assessment_ready", 2),
                                         ("assessment_received", 1),
                                         ("choice_ready", 1)])
@pytest.mark.parametrize("saved,current", [(0, .01), (.01, 0)])
def test_resume_requires_same_precision(tmp_path, monkeypatch, phase, calls, saved, current):
    backend, checkpoint, original = checkpoint_at(tmp_path, monkeypatch, phase, saved)
    client = LiveClient()
    client.answer_quantum = current
    loop, _, _ = campaign(tmp_path, monkeypatch, client=client, backend=backend, resume=True)
    with pytest.raises(ValueError, match="configuration changed"):
        loop.step()
    assert client.calls == [] and backend.actions == []
    assert CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining").two_stage_decision == json.loads(encoded(original))
    client.answer_quantum = saved
    loop, _, _ = campaign(tmp_path, monkeypatch, client=client, backend=backend, resume=True)
    loop.step()
    assert len(client.calls) == calls
    assert backend.actions == ["walk_to_coal"]


@pytest.mark.parametrize("value", [False, True, None, "0", [], 1])
def test_reencoded_invalid_saved_precision_is_rejected(tmp_path, monkeypatch, value):
    backend, checkpoint, _ = checkpoint_at(tmp_path, monkeypatch, "assessment_ready", 0)
    data = json.loads(checkpoint.read_text())
    record = data["two_stage_decision"]
    record["prepared"]["answer_quantum"] = value
    record["prepared_sha256"] = digest({"binding": record["binding"], "prepared": record["prepared"]})
    checkpoint.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    assert backend.actions == []


@pytest.mark.parametrize("phase", ["assessment_pending", "choice_pending"])
def test_ambiguous_phase_is_never_resent_with_changed_precision(tmp_path, monkeypatch, phase):
    backend, _, original = checkpoint_at(tmp_path, monkeypatch, phase, 0)
    client = LiveClient()
    client.answer_quantum = .01
    loop, _, _ = campaign(tmp_path, monkeypatch, client=client, backend=backend, resume=True)
    loop.step()
    assert client.calls == [] and backend.actions == []
    assert loop.memory.two_stage_decision == json.loads(encoded(original))


def test_received_choice_uses_saved_validation_without_current_precision(tmp_path, monkeypatch):
    backend, _, _ = checkpoint_at(tmp_path, monkeypatch, "choice_received", 0)
    client = LiveClient()
    client.answer_quantum = .01
    loop, _, _ = campaign(tmp_path, monkeypatch, client=client, backend=backend, resume=True)
    loop.step()
    assert client.calls == [] and backend.actions == ["walk_to_coal"]


@pytest.mark.parametrize("value", [False, True, None, "0", [], 1])
def test_invalid_current_precision_cannot_dispatch(tmp_path, monkeypatch, value):
    backend, checkpoint, original = checkpoint_at(tmp_path, monkeypatch, "choice_ready", 0)
    client = LiveClient()
    client.answer_quantum = value
    loop, _, _ = campaign(tmp_path, monkeypatch, client=client, backend=backend, resume=True)
    with pytest.raises(ValueError, match="configuration changed"):
        loop.step()
    assert client.calls == [] and backend.actions == []
    assert CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining").two_stage_decision == json.loads(encoded(original))


def test_missing_client_quantum_defaults_to_zero(tmp_path, monkeypatch):
    backend, _, _ = checkpoint_at(tmp_path, monkeypatch, "assessment_ready", 0)
    client = LiveClient()
    loop, _, _ = campaign(tmp_path, monkeypatch, client=client, backend=backend, resume=True)
    loop.step()
    assert len(client.calls) == 2 and backend.actions == ["walk_to_coal"]


def test_precision_change_between_calls_preserves_assessment(tmp_path, monkeypatch):
    class ChangingClient(LiveClient):
        answer_quantum = 0

        def evaluate(self, state, questions):
            result = super().evaluate(state, questions)
            self.answer_quantum = .01
            return result

    client = ChangingClient()
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    with pytest.raises(ValueError, match="configuration changed"):
        loop.step()
    saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining").two_stage_decision
    assert saved["phase"] == "assessment_received" and saved["assessment"] is not None
    assert len(client.calls) == 1 and backend.actions == []
