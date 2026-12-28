"""Long, deterministic histories retain every typed decision and wait row."""
from __future__ import annotations

import copy
from io import BytesIO
import random

import pytest

from jev_factorio.wait_record_codec import (
    MARKER, MAX_REFERENCE_ROWS, Encoder, canonical, decode_jsonl, encode_line,
    iter_stream, parse_json, persistent_wait,
)


def _record(tick: int, rng: random.Random) -> dict:
    wait = tick not in (0, 61)
    facts = {
        "inventory": {"iron": rng.randrange(20), "铜": tick % 7},
        "nearby": [{"name": name, "count": index + tick % 3}
                   for index, name in enumerate(("鉄", "cobre", "уголь")[:1 + tick % 3])],
        "measurement": 1 if tick % 2 == 0 else 1.0,
        "nested": {"always": {"name": "炉"}},
    }
    if tick % 3:
        facts["nested"]["added"] = {"items": ["石", tick]}
    if tick % 4:
        facts["nested"]["always"]["temporary"] = "present"
    state = {"tick": tick, "factory": facts,
             "stable_evidence": {"facts": ["ore-belt-furnace" * 12] * 30}}
    row = {
        "schema_version": 2, "controller": "hierarchical", "policy": "jev",
        "session_id": "session-1", "world_kind": "fle", "target": "rocket_launch",
        "process_id": 100 if tick < 85 else 101,
        "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
        "tick": tick, "status": "blocked" if wait else "ok",
        "action": "observe" if wait else "craft", "model_call": not wait,
        "state": state, "after_state": copy.deepcopy(state),
        "decision": {"source": "jev", "confidence": 0.5},
    }
    if wait:
        row["persistent_recovery"] = {
            "phase": "waiting_for_changed_game_evidence",
            "reason": "candidate evidence unchanged", "next_observation_seconds": 8.0,
        }
    return row


def _channel_row(channel: str, record: dict, tick: int) -> dict:
    if channel == "gameplay":
        return record
    return {"schema": "jev.dashboard.v1", "run_id": "run-1", "seq": tick + 1,
            "time": float(tick), "at": "2026-10-01T00:00:00+00:00",
            "kind": "decision_recorded", "stage": 7, "data": {"record": record}}


def _state(row: dict, channel: str) -> dict:
    record = row if channel == "gameplay" else row["data"]["record"]
    return record["state"]


@pytest.mark.parametrize("channel", ["gameplay", "dashboard"])
@pytest.mark.parametrize("seed", [244, 256])
def test_long_mixed_wait_history_round_trips(channel: str, seed: int):
    rng = random.Random(seed)
    encoder = Encoder(channel)
    expected, lines, delta_flags = [], [], []
    for tick in range(145):
        row = _channel_row(channel, _record(tick, rng), tick)
        # Capture independent typed bytes before the production encoder sees the row.
        expected.append(canonical(row))
        wait = persistent_wait(row, channel)
        assert wait is (tick not in (0, 61))
        prepared = encoder.prepare(row, wait=wait)
        line = encode_line(prepared)
        assert (MARKER in parse_json(line[:-1])) is prepared.is_delta
        if not wait:
            assert not prepared.is_delta
        if channel == "gameplay" and tick == 85:
            assert not prepared.is_delta  # Process identity is part of gameplay scope.
        encoder.commit(prepared, len(line))
        lines.append(line)
        delta_flags.append(prepared.is_delta)

    # Several full anchors must renew after a complete run of physical deltas,
    # independently of the decision rows and the gameplay process change.
    renewals = [i for i in range(MAX_REFERENCE_ROWS, len(lines))
                if not delta_flags[i] and i not in (61, 85)
                and all(delta_flags[i - MAX_REFERENCE_ROWS:i])]
    assert len(renewals) >= 2
    assert sum(delta_flags) > MAX_REFERENCE_ROWS * 2

    raw = b"".join(lines)
    decoded = decode_jsonl(raw, channel)
    assert len(decoded) == len(expected)
    assert [canonical(row) for row in decoded] == expected

    stream = iter_stream(BytesIO(raw), channel)
    for index, original in enumerate(expected):
        row = next(stream)
        assert canonical(row) == original, f"stream row {index}"
        # Mutate a returned anchor or delta before the next read. Later rows
        # must still use the decoder's own independent anchor and values.
        _state(row, channel)["stable_evidence"]["facts"][0] = "corrupted"
        _state(row, channel)["factory"]["nested"].clear()
    with pytest.raises(StopIteration):
        next(stream)
