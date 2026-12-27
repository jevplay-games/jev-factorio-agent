"""Saved explicit refusals survive controller crashes and state-only waits."""
from copy import deepcopy

import pytest

from jev_factorio.memory import CampaignMemory
from test_two_stage_controller import LiveClient, campaign


class ScriptedClient(LiveClient):
    def __init__(self, choice):
        super().__init__()
        self.choice = choice

    def evaluate(self, state, questions):
        result = super().evaluate(state, questions)
        if state["decision_phase"]["phase"] == "choice":
            criteria = questions["candidate"]["criteria"]
            assert set(criteria) == {"walk-iron", "walk-coal", "observe"}
            assessments = state["validated_assessments"]
            assert set(assessments) == {"walk-iron", "walk-coal"}
            assert all(not item["rejections"] for item in assessments.values())
            result["candidate"].update(
                choice=self.choice, confidence=0.9,
                probabilities={key: float(key == self.choice) for key in criteria})
        return result


def phases(client):
    return [state["decision_phase"]["phase"] for state, _ in client.calls]


@pytest.mark.parametrize("phase", ["choice_received", "settled"])
def test_saved_observe_is_finalized_once_and_changed_inventory_allows_new_choice(
        tmp_path, monkeypatch, phase):
    class PowerLoss(BaseException):
        pass

    client = ScriptedClient("observe")
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    initial = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    initial.status = "running"
    initial.reason = ""
    initial.save(checkpoint)
    save = loop._save

    def crash():
        save()
        record = loop.memory.two_stage_decision
        if record and record["phase"] == phase:
            raise PowerLoss()

    monkeypatch.setattr(loop, "_save", crash)
    with pytest.raises(PowerLoss):
        loop.step()
    assert phases(client) == ["assessment", "choice"]
    saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    assert saved.two_stage_decision["phase"] == phase
    assert saved.two_stage_decision["choice"]["candidate"]["choice"] == "observe"
    assert saved.two_stage_decision["choice"]["candidate"]["confidence"] == 0.9
    attempts = deepcopy(saved.blocked_recovery["attempts"])
    assert len(attempts) == 2
    assert attempts[0]["outcome"] == "pending"
    binding = saved.two_stage_decision["binding"]
    rejection = attempts[-1]
    assert rejection["source_revision"] == binding["source_revision"]
    assert rejection["decision_input_sha256"] == binding["input_sha256"]
    assert rejection["outcome"] == "pending"
    rejection.update(outcome="rejected", reason="model abstention")
    assert backend.actions == []

    restarted_client = ScriptedClient("walk-coal")
    resumed, _, _ = campaign(tmp_path, monkeypatch, client=restarted_client,
                             backend=backend, resume=True)
    resumed.step()
    assert phases(restarted_client) == []
    assert backend.actions == []
    assert resumed.memory.two_stage_decision["outcome"] == "model_abstention"
    assert resumed.memory.blocked_recovery["attempts"] == attempts
    assert resumed.memory.reason == "model abstention"
    assert resumed.memory.history[0] == {"kind": "retained", "marker": "original history"}

    for _ in range(3):
        backend.tick += 100
        resumed.step()
        assert phases(restarted_client) == [] and backend.actions == []
        assert resumed.memory.blocked_recovery["attempts"] == attempts

    events = [event for event in resumed.memory.history
              if event.get("kind") == "blocked_recovery_alternatives_exhausted"]
    assert len(events) == 1 and events[0]["reason"] == "model abstention"

    again_client = ScriptedClient("walk-coal")
    again, _, _ = campaign(tmp_path, monkeypatch, client=again_client,
                           backend=backend, resume=True)
    backend.tick += 100
    again.step()
    assert phases(again_client) == [] and backend.actions == []
    assert again.memory.blocked_recovery["attempts"] == attempts
    assert again.memory.two_stage_decision["outcome"] == "model_abstention"
    assert [event for event in again.memory.history
            if event.get("kind") == "blocked_recovery_alternatives_exhausted"] == events

    backend.inv["iron-ore"] = 3
    again.step()
    assert phases(again_client) == ["assessment", "choice"]
    assert backend.actions == ["walk_to_coal"]
    assert again.memory.two_stage_decision["outcome"] == "selected"
    rows = again.memory.blocked_recovery["attempts"]
    assert rows[:-1] == attempts
    assert rows[-1]["outcome"] == "selected"
    assert rows[-1]["decision_input_sha256"] != rejection["decision_input_sha256"]
