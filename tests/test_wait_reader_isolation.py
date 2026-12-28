"""A streaming consumer cannot change the decoder's retained identity."""
import copy
from io import BytesIO

import pytest

from jev_factorio.wait_record_codec import Encoder, canonical, encode_line, iter_stream


def row(channel, tick, session="one"):
    record = {
        "session_id": session, "process_id": 42,
        "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64,
                          "detail": {"branch": ["main"]}},
        "policy": {"selection": {"rules": ["safe"]}},
        "target": {"goals": ["rocket"]}, "world_kind": "mock",
        "tick": tick, "state": {"tick": tick, "facts": ["unchanged"] * 1000},
        "status": "blocked", "model_call": False,
        "persistent_recovery": {"phase": "waiting_for_changed_game_evidence"},
    }
    if channel == "gameplay":
        return record
    return {"schema": "jev.dashboard.v1", "run_id": "run", "seq": tick,
            "kind": "decision_recorded", "data": {"record": record}}


def record_of(channel, value):
    return value if channel == "gameplay" else value["data"]["record"]


def stream_for(channel, rows, waits):
    encoder = Encoder(channel)
    lines = []
    for value, wait in zip(rows, waits):
        prepared = encoder.prepare(value, wait=wait)
        assert prepared.is_delta == wait
        line = encode_line(prepared)
        encoder.commit(prepared, len(line))
        lines.append(line)
    return lines


def mutate(channel, value):
    record = record_of(channel, value)
    record["code_revision"]["detail"]["branch"].append("changed")
    record["policy"]["selection"]["rules"][0] = "changed"
    record["target"]["goals"].clear()
    record["state"]["facts"].clear()


@pytest.mark.parametrize("channel", ["gameplay", "dashboard"])
def test_stream_consumer_mutations_do_not_change_retained_anchor(channel):
    rows = [row(channel, 1), row(channel, 2), row(channel, 3),
            row(channel, 4, "replacement"), row(channel, 5, "replacement")]
    lines = stream_for(channel, rows, [False, True, True, False, True])
    reader = iter_stream(BytesIO(b"".join(lines)), channel)
    for index, expected in enumerate(rows):
        result = next(reader)
        assert canonical(result) == canonical(expected)
        if index in (0, 1, 3):
            mutate(channel, result)
    assert next(reader, None) is None


@pytest.mark.parametrize("channel", ["gameplay", "dashboard"])
@pytest.mark.parametrize("field", ["code_revision", "policy", "target"])
def test_stream_rejects_wire_anchor_with_changed_identity(channel, field):
    rows = [row(channel, 1), row(channel, 2)]
    lines = stream_for(channel, rows, [False, True])
    altered = copy.deepcopy(rows[0])
    record_of(channel, altered)[field] = {"different": True}
    # Keep mandatory revision fields valid so this exercises identity rejection.
    if field == "code_revision":
        record_of(channel, altered)[field] = {"commit": "c" * 40, "source_sha256": "b" * 64}
    reader = iter_stream(BytesIO(canonical(altered) + b"\n" + lines[1]), channel)
    assert canonical(next(reader)) == canonical(altered)
    with pytest.raises(ValueError, match="unreconstructable"):
        next(reader)
