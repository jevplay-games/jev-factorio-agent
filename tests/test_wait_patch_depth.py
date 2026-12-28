"""Depth limits apply to the physical delta as well as the source row."""
import copy
from io import BytesIO

import pytest

from jev_factorio import wait_record_codec as codec


def row(channel, tick, depth):
    value = tick
    # The gameplay field is at depth 1; the dashboard field is at depth 3.
    field_depth = 1 if channel == "gameplay" else 3
    for _ in range(depth - field_depth):
        value = {"child": value}
    record = {"session_id": "session", "process_id": 1,
              "code_revision": {"commit": "abc", "source_sha256": "def"},
              "tick": tick, "stable": "observation" * 2000}
    if channel == "gameplay":
        record["deep"] = value
        return record
    record["deep"] = value
    record.pop("stable")
    return {"schema": "jev.dashboard.v1", "run_id": "run", "kind": "decision_recorded",
            "stable": "observation" * 2000, "data": {"record": record}}


def nesting(value):
    if isinstance(value, dict):
        return max((1 + nesting(child) for child in value.values()), default=0)
    if isinstance(value, list):
        return max((1 + nesting(child) for child in value), default=0)
    return 0


def write(encoder, source, wait):
    prepared = encoder.prepare(source, wait=wait)
    line = codec.encode_line(prepared)
    encoder.commit(prepared, len(line))
    return prepared, line


@pytest.mark.parametrize("channel", ["gameplay", "dashboard"])
@pytest.mark.parametrize("depth,expect_delta", [(60, True), (64, False)])
def test_deep_changed_value_and_next_anchor(channel, depth, expect_delta):
    encoder = codec.Encoder(channel)
    rows = [row(channel, tick, depth) for tick in (1, 2, 3)]
    first, line1 = write(encoder, rows[0], False)
    second, line2 = write(encoder, rows[1], True)
    assert second.is_delta is expect_delta
    third, line3 = write(encoder, rows[2], True)
    assert third.is_delta is expect_delta
    if expect_delta:
        assert second.wire[codec.MARKER]["anchor_sha256"] == codec.digest(rows[0])
        assert third.wire[codec.MARKER]["anchor_sha256"] == codec.digest(rows[0])
        # The emitted envelope includes an inline source value at the depth limit.
        assert b'"k":"v"' in line2
        assert nesting(second.wire) == codec.MAX_JSON_DEPTH
        assert codec.parse_json(line2[:-1]) == second.wire
    else:
        assert encoder.anchor == rows[2]
    raw = line1 + line2 + line3
    assert codec.decode_jsonl(raw, channel) == rows
    assert list(codec.iter_stream(BytesIO(raw), channel)) == rows


@pytest.mark.parametrize("channel", ["gameplay", "dashboard"])
def test_full_fallback_becomes_next_delta_anchor(channel):
    encoder = codec.Encoder(channel)
    first = row(channel, 1, 64)
    second = row(channel, 2, 64)
    third = copy.deepcopy(second)
    if channel == "gameplay":
        third["tick"] = 3
    else:
        third["data"]["record"]["tick"] = 3
    a, line1 = write(encoder, first, False)
    b, line2 = write(encoder, second, True)
    c, line3 = write(encoder, third, True)
    assert not b.is_delta and c.is_delta
    assert c.wire[codec.MARKER]["anchor_sha256"] == codec.digest(second)
    raw = line1 + line2 + line3
    assert codec.decode_jsonl(raw, channel) == [first, second, third]
    assert list(codec.iter_stream(BytesIO(raw), channel)) == [first, second, third]


@pytest.mark.parametrize("bad", [float("nan"), {1: "bad"}, object()])
def test_invalid_source_is_rejected_without_changing_anchor(bad):
    encoder = codec.Encoder("gameplay")
    first = row("gameplay", 1, 10)
    write(encoder, first, False)
    invalid = row("gameplay", 2, 10)
    invalid["invalid"] = bad
    with pytest.raises(ValueError):
        encoder.prepare(invalid, wait=True)
    assert encoder.anchor == first


def test_excessive_source_depth_is_rejected():
    encoder = codec.Encoder("gameplay")
    write(encoder, row("gameplay", 1, 64), False)
    with pytest.raises(ValueError, match="nesting"):
        encoder.prepare(row("gameplay", 2, 65), wait=True)
