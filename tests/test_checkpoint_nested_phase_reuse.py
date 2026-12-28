"""Coalescing retains two-stage answers and their durable outer attempt."""
from copy import deepcopy

import jev_factorio.checkpoint_io as checkpoint_io
from jev_factorio.blocked_persistence import find_attempt
from jev_factorio.memory import CampaignMemory
from jev_factorio.two_stage_decision import encoded
from test_two_stage_controller import LiveClient, campaign


def test_nested_decision_phases_are_written_once_and_reload(tmp_path, monkeypatch):
    # The fixture installs its initial checkpoint before any measurements.
    client = LiveClient(confidence=0.37)
    loop, backend, path = campaign(tmp_path, monkeypatch, client=client)
    counts = {"capture": 0, "replace": 0}
    capture, replace = checkpoint_io.asdict, checkpoint_io.os.replace

    def counted_capture(value):
        counts["capture"] += 1
        return capture(value)

    def counted_replace(source, target):
        counts["replace"] += 1
        return replace(source, target)

    monkeypatch.setattr(checkpoint_io, "asdict", counted_capture)
    monkeypatch.setattr(checkpoint_io.os, "replace", counted_replace)
    original_save = loop._save
    observed = []
    last = None

    def ledger(mem, record):
        binding = record["binding"]
        return find_attempt(mem, binding["source_revision"], binding["input_sha256"])

    def check_loaded(checkpoint, record, row):
        loaded = CampaignMemory.load(checkpoint, backend.session_id, "bootstrap_mining")
        assert encoded(loaded.two_stage_decision) == encoded(record)
        assert ledger(loaded, record) == row

    def save_and_check():
        nonlocal last
        memory = loop.memory
        record = memory.two_stage_decision
        row = ledger(memory, record) if record else None
        state = deepcopy((record, row))
        if record is None or state == last:
            original_save()
            return
        assert row is not None
        before = counts.copy()
        original_save()
        assert counts == {key: before[key] + 1 for key in before}
        assert memory._checkpoint_metrics["status"] == "written"
        check_loaded(path, *state)
        memory.save(path)
        assert counts == {key: before[key] + 1 for key in before}
        assert memory._checkpoint_metrics["status"] == "unchanged"
        check_loaded(path, *state)
        observed.append(state)
        last = state

    monkeypatch.setattr(loop, "_save", save_and_check)
    loop.step()

    assert [(record["phase"], row["outcome"]) for record, row in observed] == [
        ("assessment_ready", "pending"),
        ("assessment_pending", "pending"),
        ("assessment_received", "pending"),
        ("choice_ready", "pending"),
        ("choice_pending", "pending"),
        ("choice_received", "pending"),
        ("settled", "pending"),
        ("settled", "rejected"),
    ]
    records = {record["phase"]: record for record, _ in observed}
    assert records["assessment_pending"]["assessment"] is None
    assert records["assessment_received"]["assessment"]
    assert records["choice_ready"]["choice_request"]["state"]["validated_assessments"]
    assert records["choice_pending"]["choice"] is None
    assert records["choice_received"]["choice"]["candidate"]["choice"] == "walk-coal"
    assert records["settled"]["outcome"] == "low_choice_confidence"
    assert len(client.calls) == 2
    assert backend.actions == []

    # A cache entry for the first path must not suppress a new installation.
    memory = loop.memory
    second = tmp_path / "second.json"
    before = counts.copy()
    memory.save(second)
    assert counts == {key: before[key] + 1 for key in before}
    assert memory._checkpoint_metrics["status"] == "written"
    check_loaded(second, memory.two_stage_decision, ledger(memory, memory.two_stage_decision))
    memory.save(second)
    assert counts == {key: before[key] + 1 for key in before}
    assert memory._checkpoint_metrics["status"] == "unchanged"
