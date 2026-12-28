"""Reconstruction depth is measured at the destination before copying."""
import copy
from unittest.mock import patch

import pytest

from jev_factorio import wait_record_codec as codec


def nested(depth):
    value = "leaf"
    for _ in range(depth):
        value = [value]
    return value


def anchor_for(channel, destination):
    revision = {"commit": "revision", "source_sha256": "source"}
    if channel == "gameplay":
        anchor = {"session_id": "session", "process_id": 1,
                  "code_revision": revision, "tick": 1}
    else:
        anchor = {"schema": "jev.dashboard.v1", "run_id": "run",
                  "data": {"record": {"session_id": "session",
                                      "code_revision": revision, "tick": 1}}}
    # Both source values are valid at depth one; the longer one is too deep
    # when placed at depth two under destination.
    anchor["exact"] = nested(codec.MAX_JSON_DEPTH - 2)
    anchor["over"] = nested(codec.MAX_JSON_DEPTH - 1)
    anchor["destination"] = {"slot": None} if destination == "object" else [None]
    return anchor


def make_wire(decoder, anchor, destination, kind, source):
    subtree = anchor[source]
    leaf = ({"k": "r", "p": [source], "h": codec.digest(subtree)}
            if kind == "reference" else {"k": "v", "v": subtree})
    inner = ({"k": "o", "d": [], "f": {"slot": leaf}}
             if destination == "object" else {"k": "a", "v": [leaf]})
    patch_node = {"k": "o", "d": [], "f": {"destination": inner}}
    output = copy.deepcopy(anchor)
    if destination == "object":
        output["destination"]["slot"] = copy.deepcopy(subtree)
    else:
        output["destination"][0] = copy.deepcopy(subtree)
    record_hash = codec.digest(output) if source == "exact" else "0" * 64
    wire = {codec.MARKER: {
        "version": codec.VERSION, "channel": decoder.channel,
        "scope_sha256": codec.digest(decoder.scope),
        "anchor_sha256": decoder.anchor_hash,
        "anchor_tick": codec._tick(anchor, decoder.channel),
        "record_tick": codec._tick(output, decoder.channel),
        "record_sha256": record_hash, "patch": patch_node,
    }}
    return wire, output


@pytest.mark.parametrize("channel", ["gameplay", "dashboard"])
@pytest.mark.parametrize("destination", ["object", "array"])
@pytest.mark.parametrize("kind", ["reference", "inline"])
def test_depth_checked_before_apply_and_anchor_remains_usable(channel, destination, kind):
    anchor = anchor_for(channel, destination)
    decoder = codec.Decoder(channel)
    decoder.decode(anchor, len(codec.canonical(anchor)) + 1)
    original_anchor = copy.deepcopy(decoder.anchor)
    state = (decoder.anchor_hash, copy.deepcopy(decoder.scope),
             decoder.rows_since_anchor, decoder.bytes_since_anchor)
    bad, _ = make_wire(decoder, anchor, destination, kind, "over")
    good, expected = make_wire(decoder, anchor, destination, kind, "exact")

    # Reference envelopes are shallow enough to pass the normal JSON parser.
    # Inline envelopes are exercised directly because their wire representation
    # would itself exceed the parser's independent nesting limit.
    if kind == "reference":
        bad = codec.parse_json(codec.canonical(bad))
        good = codec.parse_json(codec.canonical(good))

    with patch.object(codec, "_apply", wraps=codec._apply) as apply:
        with pytest.raises(ValueError, match="nesting limit"):
            decoder.decode(bad, 1000)
        apply.assert_not_called()
        assert decoder.anchor == original_anchor
        assert (decoder.anchor_hash, decoder.scope, decoder.rows_since_anchor,
                decoder.bytes_since_anchor) == state
        assert decoder.decode(good, 1000) == expected
        assert apply.called
        assert decoder.rows_since_anchor == state[2] + 1
        assert decoder.bytes_since_anchor == state[3] + 1000
