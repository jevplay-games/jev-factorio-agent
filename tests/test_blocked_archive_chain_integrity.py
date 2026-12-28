"""Offline regression coverage for committed recovery history across rotations."""
from __future__ import annotations

import hashlib
import json

import pytest

from jev_factorio import blocked_persistence
from jev_factorio.blocked_recovery_archive import archive_full_tail
from jev_factorio.memory import CampaignMemory
from test_blocked_recovery_archive import (
    SESSION, SOURCE, TARGET, _allow_storage, _encode, _fill_tail, _full_memory,
)


def _digest(number):
    return hashlib.sha256(f"decision-{number}".encode()).hexdigest()


def _capture(checkpoint):
    directory = checkpoint.with_name(checkpoint.name + ".blocked-recovery-archive")
    return checkpoint.read_bytes(), {p.name: p.read_bytes() for p in directory.iterdir()}


def _two_segments_and_tail(tmp_path, monkeypatch):
    _allow_storage(monkeypatch)
    checkpoint = tmp_path / "campaign.json"
    memory = _full_memory()
    checkpoint.write_bytes(_encode(memory))
    index = archive_full_tail(checkpoint, memory)
    index.close()
    _fill_tail(memory, 1024, 1024)
    index = archive_full_tail(checkpoint, memory)
    index.close()
    _fill_tail(memory, 2048, 2)
    checkpoint.write_bytes(_encode(memory))
    return checkpoint, memory


def _replace_head(checkpoint, memory, edit):
    directory = checkpoint.with_name(checkpoint.name + ".blocked-recovery-archive")
    old = directory / f"segment-{memory.blocked_recovery_archive['head_sha256']}.json"
    segment = json.loads(old.read_bytes())
    edit(segment)
    raw = json.dumps(segment, sort_keys=True, separators=(",", ":"),
                     allow_nan=False).encode()
    digest = hashlib.sha256(raw).hexdigest()
    replacement = directory / f"segment-{digest}.json"
    replacement.write_bytes(raw)
    replacement.chmod(0o600)
    old.unlink()
    memory.blocked_recovery_archive["head_sha256"] = digest


def test_two_segments_and_tail_keep_rejected_inputs_without_another_query(tmp_path, monkeypatch):
    checkpoint, _ = _two_segments_and_tail(tmp_path, monkeypatch)
    before = _capture(checkpoint)
    restored = CampaignMemory.load(checkpoint, SESSION, TARGET)
    index = restored._blocked_recovery_archive_index
    try:
        assert restored.blocked_recovery_archive["segment_count"] == 2
        assert len(restored.blocked_recovery["attempts"]) == 2
        for number in (0, 1023, 1024, 2047, 2048, 2049):
            digest = _digest(number)
            assert blocked_persistence.find_attempt(
                restored, SOURCE, digest, archive_index=index)["outcome"] == "rejected"
            assert blocked_persistence.was_attempted(restored, SOURCE, digest, archive_index=index)
            before_memory = _encode(restored)
            with pytest.raises(ValueError, match="already attempted"):
                blocked_persistence.record_attempt(
                    restored, SOURCE, digest, "low choice confidence", 2050, archive_index=index)
            assert _encode(restored) == before_memory
        assert not blocked_persistence.was_attempted(
            restored, SOURCE, _digest(2050), archive_index=index)
        assert _capture(checkpoint) == before
    finally:
        index.close()


@pytest.mark.parametrize(("damage", "error", "message"), [
    ("missing_predecessor", FileNotFoundError, "segment-"),
    ("sequence", ValueError, "identity or sequence is invalid"),
    ("segment_count", ValueError, "chain is incomplete"),
    ("entry_count", ValueError, "identity or sequence is invalid"),
    ("duplicate_segment", ValueError, "Duplicate archived persistent blocked-recovery attempt"),
    ("duplicate_tail", ValueError, "Duplicate archived persistent blocked-recovery attempt"),
])
def test_chain_inconsistency_refused_on_reload_without_changes(
        tmp_path, monkeypatch, damage, error, message):
    import jev_factorio.controller as controller

    checkpoint, memory = _two_segments_and_tail(tmp_path, monkeypatch)
    directory = checkpoint.with_name(checkpoint.name + ".blocked-recovery-archive")
    head = directory / f"segment-{memory.blocked_recovery_archive['head_sha256']}.json"
    if damage == "missing_predecessor":
        previous = json.loads(head.read_bytes())["previous_sha256"]
        (directory / f"segment-{previous}.json").unlink()
    elif damage == "sequence":
        _replace_head(checkpoint, memory, lambda segment: segment.__setitem__("first_sequence", 1025))
    elif damage == "segment_count":
        memory.blocked_recovery_archive["segment_count"] = 3
    elif damage == "entry_count":
        memory.blocked_recovery_archive["entry_count"] = 2047
    elif damage == "duplicate_segment":
        _replace_head(checkpoint, memory, lambda segment: segment["attempts"][0].__setitem__(
            "decision_input_sha256", _digest(0)))
    else:
        memory.blocked_recovery["attempts"][0]["decision_input_sha256"] = _digest(0)
    checkpoint.write_bytes(_encode(memory))
    before = _capture(checkpoint)
    selections = []
    monkeypatch.setattr(controller, "select_plan", lambda *args: selections.append(args))
    with pytest.raises(error, match=message):
        loaded = CampaignMemory.load(checkpoint, SESSION, TARGET)
        try:
            pytest.fail("inconsistent history was accepted")
        finally:
            loaded._blocked_recovery_archive_index.close()
    assert selections == []
    assert _capture(checkpoint) == before
