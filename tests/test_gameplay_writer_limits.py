"""Gameplay appends stay within the wait decoder's reconstruction limits."""
import json
from types import SimpleNamespace

import pytest

from jev_factorio import wait_record_codec as codec
from jev_factorio.wait_record_codec import Decoder, decode_jsonl
from test_gameplay_wait_log_continuity import writer


def test_full_anchor_at_reconstructed_limits_round_trips(monkeypatch):
    row = {"session_id": "s", "process_id": 1,
           "code_revision": {"commit": "c", "source_sha256": "h"},
           "state": {"tick": 1, "items": [1, 2]}}
    byte_count, node_count = codec._measure_json(row)
    # Physical JSONL size includes the final newline; reconstruction size does not.
    monkeypatch.setattr(codec, "MAX_RECORD_BYTES", byte_count + 1)
    monkeypatch.setattr(codec, "MAX_RECONSTRUCTED_NODES", node_count)

    prepared = codec.Encoder("gameplay").prepare(row, wait=False)
    assert Decoder("gameplay").decode(prepared.wire, len(codec.encode_line(prepared))) == row


def test_delta_over_node_budget_does_not_append_and_recovers(writer, monkeypatch):
    loop, record = writer
    anchor = record(1, False)
    original = loop.log_file.read_bytes()
    _, anchor_nodes = codec._measure_json(anchor)
    monkeypatch.setattr(codec, "MAX_RECONSTRUCTED_NODES", anchor_nodes)

    loop._planning_diagnostics = {
        "facts": ["stable observation"] * 1000, "new": "small delta"}
    with pytest.raises(ValueError, match="output budget"):
        record(2)
    assert loop.log_file.read_bytes() == original
    assert decode_jsonl(original, "gameplay") == [anchor]

    monkeypatch.setattr(codec, "MAX_RECONSTRUCTED_NODES", 1_000_000)
    loop._planning_diagnostics = {"facts": ["stable observation"] * 1000}
    recovered = record(3)
    appended = loop.log_file.read_bytes()[len(original):]
    assert decode_jsonl(appended, "gameplay") == [recovered]


def test_spaced_full_line_over_limit_is_rejected_before_append(writer, monkeypatch):
    loop, record = writer
    loop._planning_diagnostics = {"facts": ["x"]}
    anchor = record(1, False)
    original = loop.log_file.read_bytes()
    real_dumps = json.dumps

    def limit_full_line(value, *args, **kwargs):
        rendered = real_dumps(value, *args, **kwargs)
        if kwargs.get("separators") is None:
            compact_size = len(real_dumps(value, separators=(",", ":"),
                                          allow_nan=False).encode("utf-8")) + 1
            assert len(rendered.encode("utf-8")) + 1 > compact_size
            monkeypatch.setattr(codec, "MAX_RECORD_BYTES", compact_size)
            monkeypatch.setattr("jev_factorio.controller.MAX_RECORD_BYTES", compact_size)
        return rendered

    monkeypatch.setattr("jev_factorio.controller.json",
                        SimpleNamespace(dumps=limit_full_line))
    with pytest.raises(ValueError, match="byte limit"):
        record(2, False)
    assert loop.log_file.read_bytes() == original
    monkeypatch.setattr(codec, "MAX_RECORD_BYTES", 16 * 1024 * 1024)
    monkeypatch.setattr("jev_factorio.controller.MAX_RECORD_BYTES", 16 * 1024 * 1024)
    monkeypatch.setattr("jev_factorio.controller.json", json)
    assert decode_jsonl(original, "gameplay") == [anchor]

    loop._planning_diagnostics = {"facts": ["stable observation"] * 1000}
    recovered = record(3, False)
    appended = loop.log_file.read_bytes()[len(original):]
    assert decode_jsonl(appended, "gameplay") == [recovered]
