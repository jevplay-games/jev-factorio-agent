"""Exercise archival through the real offline campaign decision boundary."""
from copy import deepcopy

import pytest

from jev_factorio import operational_safety, two_stage_decision as protocol
from jev_factorio.memory import CampaignMemory
from test_two_stage_controller import LiveClient, campaign


def settled_campaign(tmp_path, monkeypatch):
    client = LiveClient(confidence=0.37)
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    loop.step()
    assert len(client.calls) == 2
    assert backend.actions == []
    previous = deepcopy(loop.memory.two_stage_decision)
    assert previous["phase"] == "settled"
    assert previous["outcome"] == "low_choice_confidence"
    saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    assert protocol.encoded(saved.two_stage_decision) == protocol.encoded(previous)
    assert saved.blocked_recovery["attempts"][-1]["outcome"] == "rejected"
    path = loop._safety.directory / "two-stage-decisions" / (protocol.digest(previous) + ".json")
    backend.inv["iron-ore"] = backend.inv.get("iron-ore", 0) + 1
    return loop, backend, checkpoint, client, previous, path


def assert_previous_checkpoint(checkpoint, backend, previous):
    saved = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
    assert protocol.encoded(saved.two_stage_decision) == protocol.encoded(previous)
    assert saved.blocked_recovery["attempts"][-1]["outcome"] == "rejected"


def assert_archive(path, previous):
    assert protocol.encoded(operational_safety.read_json(path)) == protocol.encoded(previous)


@pytest.mark.parametrize("preexisting", [False, True])
def test_archive_is_readable_before_second_assessment(tmp_path, monkeypatch, preexisting):
    loop, backend, _, client, previous, path = settled_campaign(tmp_path, monkeypatch)
    if preexisting:
        operational_safety.atomic_json(path, previous)
        original_bytes = path.read_bytes()

    evaluate = client.evaluate

    def verify_archive(state, questions):
        assert state["decision_phase"]["phase"] == ("assessment" if len(client.calls) == 2 else "choice")
        assert_archive(path, previous)
        if preexisting:
            assert path.read_bytes() == original_bytes
        return evaluate(state, questions)

    monkeypatch.setattr(client, "evaluate", verify_archive)
    loop.step()
    assert len(client.calls) == 4
    assert backend.actions == []
    assert_archive(path, previous)
    assert protocol.encoded(loop.memory.two_stage_decision) != protocol.encoded(previous)


def test_conflicting_archive_stops_before_next_call(tmp_path, monkeypatch):
    loop, backend, checkpoint, client, previous, path = settled_campaign(tmp_path, monkeypatch)
    conflicting = {"conflicting": "retained evidence"}
    operational_safety.atomic_json(path, conflicting)
    original_bytes = path.read_bytes()
    with pytest.raises(ValueError, match="archive changed"):
        loop.step()
    assert len(client.calls) == 2 and backend.actions == []
    assert path.read_bytes() == original_bytes
    assert_previous_checkpoint(checkpoint, backend, previous)


def test_archive_write_failure_stops_before_next_call(tmp_path, monkeypatch):
    loop, backend, checkpoint, client, previous, path = settled_campaign(tmp_path, monkeypatch)
    atomic_json = operational_safety.atomic_json

    def fail_archive(destination, value):
        if destination == path:
            raise OSError("injected archive write failure")
        return atomic_json(destination, value)

    monkeypatch.setattr(operational_safety, "atomic_json", fail_archive)
    with pytest.raises(OSError, match="injected archive write failure"):
        loop.step()
    assert len(client.calls) == 2 and backend.actions == []
    assert not path.exists()
    assert_previous_checkpoint(checkpoint, backend, previous)


def test_restart_reuses_archive_after_interruption_before_replacement_save(tmp_path, monkeypatch):
    loop, backend, checkpoint, client, previous, path = settled_campaign(tmp_path, monkeypatch)
    save = loop._save

    class PowerLoss(BaseException):
        pass

    def interrupt_before_replacement():
        record = loop.memory.two_stage_decision
        if record is not None and protocol.encoded(record) != protocol.encoded(previous):
            assert_archive(path, previous)
            raise PowerLoss()
        save()

    monkeypatch.setattr(loop, "_save", interrupt_before_replacement)
    with pytest.raises(PowerLoss):
        loop.step()
    assert len(client.calls) == 2 and backend.actions == []
    assert_previous_checkpoint(checkpoint, backend, previous)
    original_bytes = path.read_bytes()

    resumed_client = LiveClient(confidence=0.37)
    resumed, _, _ = campaign(tmp_path, monkeypatch, client=resumed_client,
                             backend=backend, resume=True)
    evaluate = resumed_client.evaluate

    def verify_reuse(state, questions):
        assert_archive(path, previous)
        assert path.read_bytes() == original_bytes
        return evaluate(state, questions)

    monkeypatch.setattr(resumed_client, "evaluate", verify_reuse)
    resumed.step()
    assert len(resumed_client.calls) == 2 and backend.actions == []
    assert path.read_bytes() == original_bytes
    assert protocol.encoded(resumed.memory.two_stage_decision) != protocol.encoded(previous)
