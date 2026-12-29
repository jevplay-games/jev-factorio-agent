from __future__ import annotations

import hashlib
import json

import pytest

from jev_factorio.blocked_recovery_archive import archive_full_tail, build_index
from jev_factorio.checkpoint_io import checkpoint_data
from jev_factorio.memory import CampaignMemory


SESSION = "selection-index-campaign"
TARGET = "rocket_launch"
SOURCE_A = {"commit": "2" * 40, "source_sha256": "c" * 64}
SOURCE_B = {"commit": "3" * 40, "source_sha256": "d" * 64}


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _selection(state: str, candidate: str, revision=SOURCE_A):
    return {
        "source_revision": revision.copy(),
        "decision_input_sha256": _hash("input-" + state + candidate + revision["commit"]),
        "reason": "low choice confidence",
        "tick": 0,
        "outcome": "rejected",
        "selection_batch": {
            "schema": 1, "state_sha256": _hash(state),
            "frontier_sha256": _hash("frontier-" + state),
            "request_sha256": _hash("request-" + state + candidate),
            "offered": [{"plan_id": candidate, "candidate_sha256": _hash(candidate)}],
        },
    }


def _memory(rows):
    memory = CampaignMemory(SESSION, TARGET, status="running", last_tick=10)
    memory.blocked_recovery = {
        "schema": 1, "session_id": SESSION, "source_revision": SOURCE_A.copy(),
        "attempts": rows, "last_input_sha256": rows[-1]["decision_input_sha256"],
        "wait_level": 1,
    }
    return memory


def _rotation_rows(rows):
    """Pad a fixture to the archive rotation boundary with unrelated states."""
    rows = list(rows)
    rows.extend(_selection(f"padding-{index}", f"padding-candidate-{index}")
                for index in range(1024 - len(rows)))
    return rows


def _encode(memory):
    return json.dumps(checkpoint_data(memory), sort_keys=True, allow_nan=False).encode()


def _allow_storage(monkeypatch):
    from jev_factorio import operational_safety
    monkeypatch.setattr(operational_safety, "storage_ready", lambda *a, **k: True)


def test_rotated_archive_filters_state_before_decoding_payloads(tmp_path, monkeypatch):
    import jev_factorio.blocked_recovery_archive as archive

    _allow_storage(monkeypatch)
    rows = [_selection(f"unrelated-{i}", f"candidate-{i}") for i in range(1021)]
    rows += [_selection("wanted", f"wanted-{i}") for i in range(3)]
    checkpoint = tmp_path / "campaign.json"
    memory = _memory(rows)
    checkpoint.write_bytes(_encode(memory))
    rotated = archive_full_tail(checkpoint, memory)
    rotated.close()
    checkpoint.write_bytes(_encode(memory))
    index = build_index(checkpoint, memory)
    decoded = []
    real_loads = archive.json.loads

    def count_payload(value, *args, **kwargs):
        if isinstance(value, str) and '"selection_batch"' in value:
            decoded.append(value)
        return real_loads(value, *args, **kwargs)

    monkeypatch.setattr(archive.json, "loads", count_payload)
    try:
        found = index.selection_attempts(SOURCE_A, _hash("wanted"), memory=memory)
        assert len(found) == 3
        assert len(decoded) == 3
        assert index.selection_attempts(SOURCE_A, _hash("missing"), memory=memory) == []
        assert len(decoded) == 3
    finally:
        index.close()


def test_selection_index_is_source_bound_and_rejects_duplicate_candidate(tmp_path, monkeypatch):
    _allow_storage(monkeypatch)
    rows = [_selection("same", "candidate-a", SOURCE_A),
            _selection("same", "candidate-b", SOURCE_B)]
    memory = _memory(rows)
    checkpoint = tmp_path / "campaign.json"
    checkpoint.write_bytes(_encode(memory))
    index = build_index(checkpoint, memory)
    try:
        assert len(index.selection_attempts(SOURCE_A, _hash("same"), memory=memory)) == 1
        assert len(index.selection_attempts(SOURCE_B, _hash("same"), memory=memory)) == 1
    finally:
        index.close()

    duplicate_rows = _rotation_rows([
        _selection("same", "candidate-a", SOURCE_A),
        _selection("same", "candidate-b", SOURCE_A),
    ])
    duplicate_rows[1]["selection_batch"]["offered"][0]["candidate_sha256"] = (
        duplicate_rows[0]["selection_batch"]["offered"][0]["candidate_sha256"])
    duplicate_memory = _memory(duplicate_rows)
    duplicate_checkpoint = tmp_path / "duplicate.json"
    duplicate_checkpoint.write_bytes(_encode(duplicate_memory))
    duplicate_rotated = archive_full_tail(duplicate_checkpoint, duplicate_memory)
    duplicate_rotated.close()
    duplicate_checkpoint.write_bytes(_encode(duplicate_memory))
    duplicate_index = build_index(duplicate_checkpoint, duplicate_memory)
    try:
        with pytest.raises(ValueError, match="already offered"):
            duplicate_index.selection_attempts(SOURCE_A, _hash("same"), memory=duplicate_memory)
    finally:
        duplicate_index.close()


def test_changed_archive_after_indexing_fails_selection_lookup(tmp_path, monkeypatch):
    _allow_storage(monkeypatch)
    memory = _memory(_rotation_rows([_selection("wanted", "candidate")]))
    checkpoint = tmp_path / "campaign.json"
    checkpoint.write_bytes(_encode(memory))
    rotated = archive_full_tail(checkpoint, memory)
    rotated.close()
    checkpoint.write_bytes(_encode(memory))
    index = build_index(checkpoint, memory)
    segment = checkpoint.with_name(checkpoint.name + ".blocked-recovery-archive") / (
        "segment-" + memory.blocked_recovery_archive["head_sha256"] + ".json")
    try:
        with segment.open("ab") as output:
            output.write(b"tamper")
        with pytest.raises(ValueError, match="changed after verification"):
            index.selection_attempts(SOURCE_A, _hash("wanted"), memory=memory)
    finally:
        index.close()
