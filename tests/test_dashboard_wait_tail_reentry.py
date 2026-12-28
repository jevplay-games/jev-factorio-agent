"""Exercise bounded dashboard tail re-entry with real compact wait events."""
import json

import pytest

from jev_factorio.dashboard import EventWriter, Monitor
from jev_factorio.wait_record_codec import MARKER, digest


WINDOW = 2 * 1024 * 1024


def record(tick, decision, *, wait=True):
    return {
        "session_id": "tail-test", "world_kind": "mock", "target": "rocket_launch",
        "policy": "jev", "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
        "tick": tick, "state": {"tick": tick, "observed": ["x" * 1800] * 80},
        "decision": decision, "status": "blocked", "model_call": not wait,
        "persistent_recovery": {"phase": "waiting_for_changed_game_evidence"},
    }


def drain(monitor):
    for _ in range(16):
        monitor.poll()
        if monitor.tail.status == "following":
            return
    pytest.fail("monitor did not reach the end of the bounded file")


@pytest.mark.parametrize("reset", ["replacement", "truncation"])
def test_tail_gap_then_fresh_anchor_and_compact_waits(tmp_path, reset):
    source = tmp_path / "writer.jsonl"
    active = tmp_path / "active.jsonl"
    reference = tmp_path / "reference.jsonl"
    with EventWriter(source) as writer:
        writer.emit("decision_recorded", 7, record=record(10, "old decision"))
        old = source.read_bytes()
        writer.emit("decision_recorded", 7, record=record(11, "orphan decision"))
        orphan = source.read_bytes()[len(old):]
        old_row, orphan_row = json.loads(old), json.loads(orphan)
        assert orphan_row[MARKER]["anchor_sha256"] == digest(old_row)

        # The monitor has a usable old anchor and a partially written next line.
        active.write_bytes(old + orphan[:30])
        monitor = Monitor(active)
        drain(monitor)
        assert monitor.view["decision"] == "old decision"
        assert monitor.tail.pending == orphan[:30]
        previous_identity = monitor.tail.identity
        previous_offset = monitor.tail.offset

        if reset == "replacement":
            # Real writer events place the initial two-MiB seek inside the old
            # full record; the next complete decision is its orphaned delta.
            for _ in range(32):
                if source.stat().st_size > WINDOW + 1000:
                    break
                writer.emit("padding", 2, values=["p" * 1800] * 50)
            else:
                pytest.fail("writer did not produce a large enough file")
            new_bytes = source.read_bytes()
            seek = len(new_bytes) - WINDOW
            assert 0 < seek < len(old) - 1
            assert new_bytes[seek - 1:seek] != b"\n"
            replacement = tmp_path / "replacement.jsonl"
            replacement.write_bytes(new_bytes)
            replacement.replace(active)
        else:
            # Preserve the inode and force the size below the previous offset.
            assert len(orphan) < previous_offset
            active.write_bytes(orphan)
            assert (active.stat().st_dev, active.stat().st_ino) == previous_identity

        drain(monitor)
        assert monitor.reconstruction_status == "gap"
        assert monitor.view.get("state", {}) == {}
        assert monitor.view.get("decision") is None
        assert "persistent_recovery" not in monitor.view
        assert monitor._dashboard_decoder.anchor is None
        assert monitor.rejected >= 1
        assert monitor.tail.pending == b""

        # A non-wait decision is a fresh full anchor; following waits must be
        # genuine deltas, reconstructed identically to a reader from that anchor.
        start = source.stat().st_size
        writer.emit("decision_recorded", 7, record=record(20, "new decision", wait=False))
        writer.emit("decision_recorded", 7, record=record(21, "new decision"))
        writer.emit("decision_recorded", 7, record=record(22, "latest decision"))
        assert not writer.disabled
        fresh = source.read_bytes()[start:]
        rows = [json.loads(line) for line in fresh.splitlines()]
        assert MARKER not in rows[0]
        assert all(row[MARKER]["anchor_sha256"] == digest(rows[0]) for row in rows[1:])
        with active.open("ab") as stream:
            stream.write(fresh)
        reference.write_bytes(fresh)
        complete = Monitor(reference)
        drain(monitor)
        drain(complete)
        assert monitor.reconstruction_status == complete.reconstruction_status == "ok"
        for key in ("tick", "state", "decision", "persistent_recovery"):
            assert monitor.view[key] == complete.view[key]
        assert monitor.view["tick"] == 22
        assert monitor.view["state"]["tick"] == 22
        assert monitor.view["decision"] == "latest decision"
        assert monitor.view["persistent_recovery"]["phase"] == "waiting_for_changed_game_evidence"
