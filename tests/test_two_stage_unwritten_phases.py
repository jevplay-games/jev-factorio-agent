"""A failed phase write must leave only the preceding durable checkpoint."""
from copy import deepcopy

import pytest

from jev_factorio.memory import CampaignMemory
from test_two_stage_controller import LiveClient, campaign


@pytest.mark.parametrize("unwritten,previous,calls", [
    ("assessment_received", "assessment_pending", 1),
    ("choice_received", "choice_pending", 2),
    ("settled", "choice_received", 2),
])
def test_unwritten_phase_survives_two_restarts(tmp_path, monkeypatch, unwritten, previous, calls):
    client = LiveClient()
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    save = loop._save
    before = None

    class SaveFailure(BaseException):
        pass

    def fail_before_write():
        nonlocal before
        record = loop.memory.two_stage_decision
        if record and record["phase"] == unwritten:
            if unwritten != "settled" or record["outcome"] == "selected":
                before = checkpoint.read_bytes()
                raise SaveFailure()
        save()

    monkeypatch.setattr(loop, "_save", fail_before_write)
    with pytest.raises(SaveFailure):
        loop.step()
    assert before is not None and checkpoint.read_bytes() == before
    assert len(client.calls) == calls
    assert backend.actions == []
    saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    assert saved.two_stage_decision["phase"] == previous
    assert saved.blocked_recovery["attempts"][-1]["outcome"] == "pending"
    original_attempt = deepcopy(saved.blocked_recovery["attempts"][-1])
    attempts = deepcopy(saved.blocked_recovery["attempts"])
    history = deepcopy(saved.history)
    assert history[0] == {"kind": "retained", "marker": "original history"}
    assert saved.failures == {"old-plan": 2}

    for restart in range(2):
        resumed, _, _ = campaign(tmp_path, monkeypatch, client=client,
                                 backend=backend, resume=True)
        resumed.step()
        saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
        expected_calls = calls + (2 if previous == "choice_received" and restart == 1 else 0)
        assert len(client.calls) == expected_calls
        assert saved.history[:len(history)] == history
        history = deepcopy(saved.history)
        assert saved.failures == {"old-plan": 2}
        assert saved.blocked_recovery["attempts"][:len(attempts) - 1] == attempts[:-1]
        recovered_attempt = saved.blocked_recovery["attempts"][len(attempts) - 1]
        assert recovered_attempt["decision_input_sha256"] == original_attempt["decision_input_sha256"]
        if previous.endswith("_pending"):
            assert saved.two_stage_decision["phase"] == previous
            assert recovered_attempt["outcome"] == "provider_blocked"
            assert backend.actions == []
        else:
            assert saved.two_stage_decision["phase"] == "settled"
            assert saved.two_stage_decision["outcome"] == "selected"
            assert recovered_attempt["outcome"] == "selected"
            assert backend.actions == ["walk_to_coal"]
        attempts = deepcopy(saved.blocked_recovery["attempts"])


def test_identical_answers_succeed_without_failure(tmp_path, monkeypatch):
    client = LiveClient()
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    loop.step()
    saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    assert len(client.calls) == 2
    assert backend.actions == ["walk_to_coal"]
    assert saved.two_stage_decision["outcome"] == "selected"
    assert saved.blocked_recovery["attempts"][-1]["outcome"] == "selected"
    assert saved.history[0] == {"kind": "retained", "marker": "original history"}
