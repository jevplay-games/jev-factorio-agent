"""A physical partial compact wait stays pending until its newline arrives."""
import json

import pytest

from jev_factorio.dashboard import Monitor, SCHEMA
from jev_factorio.wait_record_codec import Encoder, MARKER, encode_line


REVISION = {"commit": "a" * 40, "source_sha256": "b" * 64}


def decision_record(tick, decision, attempts):
    return {
        "session_id": "partial-wait-test",
        "process_id": 123,
        "code_revision": REVISION,
        "world_kind": "fle",
        "target": "rocket_launch",
        "policy": "jev",
        "tick": tick,
        "action": "observe",
        "outcome": "blocked wait",
        "status": "blocked",
        "model_call": False,
        "state": {"tick": tick, "session_id": "partial-wait-test",
                  "evidence": ["ore", "belt", "furnace"] * 300},
        "decision": decision,
        "persistent_recovery": {
            "phase": "waiting_for_changed_game_evidence",
            "reason": "still waiting",
            "recorded_attempts": attempts,
            "next_observation_seconds": 30,
        },
    }


def wrapped_dashboard(record):
    return {
        "schema": SCHEMA,
        "run_id": "partial-wait-test",
        "seq": record["tick"],
        "time": 1000 + record["tick"],
        "at": f"2026-09-23T20:00:{record['tick']:02d}+00:00",
        "kind": "decision_recorded",
        "stage": 7,
        "data": {"record": record},
    }


def make_lines(channel):
    first = decision_record(10, "anchor decision", 1)
    changed = decision_record(11, "等待鉱石", 2)
    rows = ([wrapped_dashboard(first), wrapped_dashboard(changed)]
            if channel == "dashboard" else [first, changed])
    encoder = Encoder(channel)
    anchor = encoder.prepare(rows[0], wait=False)
    anchor_line = encode_line(anchor)
    encoder.commit(anchor, len(anchor_line))
    delta = encoder.prepare(rows[1], wait=True)
    assert delta.is_delta and MARKER in delta.wire
    delta_line = encode_line(delta)
    return anchor_line, delta_line, rows[1]


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("split_kind", ["inside-json", "before-newline"])
def test_compact_wait_partial_line_is_preserved(tmp_path, legacy, split_kind):
    channel = "gameplay" if legacy else "dashboard"
    anchor, delta, changed = make_lines(channel)
    # The JSON string is escaped on the wire; split within that encoded field.
    split = len(delta) - 1 if split_kind == "before-newline" else delta.index(b"\\u") + 3
    path = tmp_path / ("gameplay.jsonl" if legacy else "dashboard.jsonl")
    path.write_bytes(anchor + delta[:split])
    monitor = Monitor(path, legacy=legacy)
    monitor.poll()

    assert monitor.view["decision"] == "anchor decision"
    assert monitor.tail.pending == delta[:split]
    assert monitor.tail.invalid == monitor.rejected == 0
    assert monitor.reconstruction_status == "ok"

    with path.open("ab") as stream:
        stream.write(delta[split:])
    monitor.poll()

    assert monitor.tail.pending == b""
    assert monitor.tail.invalid == monitor.rejected == 0
    assert monitor.reconstruction_status == "ok"
    assert monitor.view["decision"] == "等待鉱石"
    assert monitor.view["tick"] == 11
    assert monitor.view["persistent_recovery"]["recorded_attempts"] == 2

    full_path = tmp_path / ("gameplay-full.jsonl" if legacy else "dashboard-full.jsonl")
    full_path.write_bytes(anchor + (json.dumps(changed, ensure_ascii=True) + "\n").encode())
    full_monitor = Monitor(full_path, legacy=legacy)
    full_monitor.poll()
    assert {key: monitor.view[key] for key in ("decision", "tick", "persistent_recovery")} == {
        key: full_monitor.view[key] for key in ("decision", "tick", "persistent_recovery")
    }
