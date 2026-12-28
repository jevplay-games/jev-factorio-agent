"""Malformed wire and reconstructed roots fail consistently across readers."""
from io import BytesIO

import pytest

from jev_factorio import wait_record_codec as codec


@pytest.fixture(params=["gameplay", "dashboard"])
def channel(request):
    return request.param


def anchor_for(channel):
    record = {"session_id": "session", "process_id": 1,
              "code_revision": {"commit": "a", "source_sha256": "b"}, "tick": 1}
    if channel == "gameplay":
        return record
    return {"schema": "jev.dashboard.v1", "run_id": "run", "kind": "decision_recorded",
            "data": {"record": record}}


def line(row):
    return codec.canonical(row) + b"\n"


def envelope(channel, anchor, root):
    scope = codec._scope(channel, anchor)
    return {codec.MARKER: {
        "version": codec.VERSION, "channel": channel,
        "scope_sha256": codec.digest(scope), "anchor_sha256": codec.digest(anchor),
        "anchor_tick": codec._tick(anchor, channel), "record_tick": codec._tick(anchor, channel),
        "record_sha256": codec.digest(root), "patch": {"k": "v", "v": root},
    }}


@pytest.mark.parametrize("root", [None, [], [1], False, 3, "text"])
def test_nonobject_wire_rejected_by_all_readers(channel, root):
    raw = line(root)
    with pytest.raises(ValueError, match="object"):
        codec.Decoder(channel).decode(root, len(raw))
    with pytest.raises(ValueError):
        codec.decode_jsonl(raw, channel)
    with pytest.raises(ValueError, match="line 1"):
        list(codec.iter_stream(BytesIO(raw), channel))


@pytest.mark.parametrize("root", [None, [], [1], False, 3, "text"])
def test_inline_nonobject_reconstruction_rejected_after_anchor(channel, root):
    anchor = anchor_for(channel)
    bad = envelope(channel, anchor, root)
    decoder = codec.Decoder(channel)
    decoder.decode(anchor, len(line(anchor)))
    with pytest.raises(ValueError):
        decoder.decode(bad, len(line(bad)))
    raw = line(anchor) + line(bad)
    with pytest.raises(ValueError):
        codec.decode_jsonl(raw, channel)
    with pytest.raises(ValueError, match="line 2"):
        list(codec.iter_stream(BytesIO(raw), channel))


def test_reconstructed_marker_rejected_without_replacing_anchor(channel):
    anchor = anchor_for(channel)
    replacement = dict(anchor, **{codec.MARKER: {"nested": "envelope"}})
    bad = envelope(channel, anchor, replacement)
    decoder = codec.Decoder(channel)
    decoder.decode(anchor, len(line(anchor)))
    original_state = (decoder.anchor, decoder.anchor_hash, decoder.scope,
                      decoder.rows_since_anchor, decoder.bytes_since_anchor)
    with pytest.raises(ValueError):
        decoder.decode(bad, len(line(bad)))
    assert (decoder.anchor, decoder.anchor_hash, decoder.scope,
            decoder.rows_since_anchor, decoder.bytes_since_anchor) == original_state
    valid = envelope(channel, anchor, anchor)
    assert decoder.decode(valid, len(line(valid))) == anchor
    raw = line(anchor) + line(bad)
    with pytest.raises(ValueError):
        codec.decode_jsonl(raw, channel)
    with pytest.raises(ValueError, match="line 2"):
        list(codec.iter_stream(BytesIO(raw), channel))


def test_ordinary_and_historical_rows_stay_readable(channel):
    anchor = anchor_for(channel)
    ordinary = {"kind": "cycle_started", "data": {"value": 1}}
    legacy = dict(anchor, compact_record="persistent_wait",
                  history=[{"omitted": "persistent_wait_repeat"}])
    rows = [ordinary, legacy]
    raw = b"".join(map(line, rows))
    assert codec.decode_jsonl(raw, channel) == rows
    assert list(codec.iter_stream(BytesIO(raw), channel)) == rows
