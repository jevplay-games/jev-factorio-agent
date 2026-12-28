"""Savings gates use canonical payload bytes, while retention counts JSONL bytes."""

import copy

import pytest

from jev_factorio import wait_record_codec as codec


def record(channel, tick, shared, changed):
    row = {
        "session_id": "session", "process_id": 7,
        "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
        "tick": tick, "status": "blocked", "model_call": False,
        "persistent_recovery": {"phase": "waiting_for_changed_game_evidence"},
        "state": {"tick": tick, "shared": "x" * shared,
                  "changed": ("a" if tick == 1 else "b") * changed},
    }
    if channel == "gameplay":
        return row
    return {"schema": "jev.dashboard.v1", "run_id": "run", "seq": tick,
            "kind": "decision_recorded", "data": {"record": row}}


def candidate(encoder, row, monkeypatch):
    # Obtain the actual envelope even when the production policy rejects it.
    with monkeypatch.context() as probe:
        probe.setattr(codec, "MIN_SAVINGS_BYTES", 0)
        probe.setattr(codec, "MIN_SAVINGS_RATIO", 0)
        result = encoder.prepare(row, wait=True)
    assert result.is_delta
    return result


def check_stream(encoder, first, second, expected, proposed):
    selected = encoder.prepare(second, wait=True)
    assert selected.is_delta is expected
    assert selected.wire == (proposed.wire if expected else second)
    line = codec.encode_line(selected)
    assert line == codec.canonical(selected.wire) + b"\n"
    encoder.commit(selected, len(line))
    anchor = first if expected else second
    assert encoder.anchor == anchor
    assert encoder.anchor_hash == codec.digest(anchor)
    assert encoder.bytes_since_anchor == (len(codec.canonical(first)) + 1 + len(line)
                                          if expected else len(line))

    # Repeating the second full record permits a delta against either anchor.
    third = copy.deepcopy(second)
    following = encoder.prepare(third, wait=True)
    assert following.is_delta
    assert following.wire[codec.MARKER]["anchor_sha256"] == codec.digest(anchor)
    following_line = codec.encode_line(following)
    encoder.commit(following, len(following_line))
    first_line = codec.canonical(first) + b"\n"
    assert codec.decode_jsonl(first_line + line + following_line, encoder.channel) == [
        first, second, third
    ]


@pytest.mark.parametrize("channel,shared,changed,full_size,wire_size,absolute,percentage", [
    ("gameplay", 700, 0, 1051, 925, False, True),
    ("gameplay", 700, 3000, 4051, 3925, False, False),
    ("gameplay", 1000, 0, 1351, 925, True, True),
    ("gameplay", 1000, 10000, 11351, 10925, True, False),
    ("dashboard", 900, 0, 1349, 1154, False, True),
    ("dashboard", 900, 3000, 4349, 4154, False, False),
    ("dashboard", 1000, 0, 1449, 1154, True, True),
    ("dashboard", 1000, 3000, 4449, 4154, True, False),
])
def test_default_independent_savings_gates(channel, shared, changed, full_size,
                                           wire_size, absolute, percentage, monkeypatch):
    first, second = (record(channel, tick, shared, changed) for tick in (1, 2))
    encoder = codec.Encoder(channel)
    initial = encoder.prepare(first, wait=False)
    assert not initial.is_delta
    encoder.commit(initial, len(codec.encode_line(initial)))
    proposed = candidate(encoder, second, monkeypatch)
    assert len(codec.canonical(second)) == full_size
    assert len(codec.canonical(proposed.wire)) == wire_size
    assert len(codec.encode_line(proposed)) == wire_size + 1
    assert (full_size - wire_size >= codec.MIN_SAVINGS_BYTES) is absolute
    assert (wire_size <= full_size * (1 - codec.MIN_SAVINGS_RATIO)) is percentage
    check_stream(encoder, first, second, absolute and percentage, proposed)


@pytest.mark.parametrize("channel", ["gameplay", "dashboard"])
@pytest.mark.parametrize("gate,miss", [("bytes", 0), ("bytes", 1),
                                        ("ratio", 0), ("ratio", 1)])
def test_equal_cutoff_and_one_byte_miss(channel, gate, miss, monkeypatch):
    first, second = (record(channel, tick, 1000, 0) for tick in (1, 2))
    encoder = codec.Encoder(channel)
    initial = encoder.prepare(first, wait=False)
    encoder.commit(initial, len(codec.encode_line(initial)))
    proposed = candidate(encoder, second, monkeypatch)
    full_size = len(codec.canonical(second))
    wire_size = len(codec.canonical(proposed.wire))
    assert (full_size, wire_size) == ((1351, 925) if channel == "gameplay" else (1449, 1154))
    assert len(codec.encode_line(proposed)) == wire_size + 1
    if gate == "bytes":
        monkeypatch.setattr(codec, "MIN_SAVINGS_BYTES", full_size - wire_size + miss)
        monkeypatch.setattr(codec, "MIN_SAVINGS_RATIO", 0)
        assert full_size - codec.MIN_SAVINGS_BYTES == wire_size - miss
    else:
        monkeypatch.setattr(codec, "MIN_SAVINGS_BYTES", 0)
        monkeypatch.setattr(codec, "MIN_SAVINGS_RATIO", 1 - (wire_size - miss) / full_size)
        assert full_size * (1 - codec.MIN_SAVINGS_RATIO) == wire_size - miss
    check_stream(encoder, first, second, miss == 0, proposed)
