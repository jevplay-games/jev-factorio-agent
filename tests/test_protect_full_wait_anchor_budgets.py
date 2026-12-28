"""Full rows are bounded before any anchor is retained or returned."""
from io import BytesIO
import json

import pytest

from jev_factorio import wait_record_codec as codec


@pytest.fixture(params=["gameplay", "dashboard"])
def channel(request):
    return request.param


def anchor(channel, **fields):
    record = {"session_id": "s", "process_id": 1,
              "code_revision": {"commit": "c", "source_sha256": "h"}, **fields}
    if channel == "gameplay":
        return record
    return {"schema": "jev.dashboard.v1", "run_id": "r", "kind": "decision_recorded",
            "data": {"record": record}}


def raw_line(row):
    return json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def read_all(row, channel):
    raw = raw_line(row)
    return (codec.Decoder(channel).decode(row, len(raw)),
            codec.decode_jsonl(raw, channel),
            list(codec.iter_stream(BytesIO(raw), channel)))


@pytest.mark.parametrize("kind", ["anchor", "ordinary", "legacy"])
def test_canonical_unicode_bytes_boundary_for_all_readers(monkeypatch, channel, kind):
    row = anchor(channel, text="😀" * 20)
    if kind == "ordinary":
        row = {"text": "😀" * 20}
    if kind == "legacy":
        row["compact_record"] = "persistent_wait"
    raw = raw_line(row)
    canonical_size = len(codec.canonical(row))
    assert len(raw) < canonical_size
    monkeypatch.setattr(codec, "MAX_RECORD_BYTES", canonical_size)
    assert read_all(row, channel) == (row, [row], [row])
    monkeypatch.setattr(codec, "MAX_RECORD_BYTES", canonical_size - 1)
    for read in (lambda: codec.Decoder(channel).decode(row, len(raw)),
                 lambda: codec.decode_jsonl(raw, channel),
                 lambda: list(codec.iter_stream(BytesIO(raw), channel))):
        with pytest.raises(ValueError):
            read()


def test_wide_list_node_boundary_for_all_readers(monkeypatch, channel):
    row = anchor(channel, values=[0] * 40)
    nodes = codec._measure_json(row)[1]
    monkeypatch.setattr(codec, "MAX_RECONSTRUCTED_NODES", nodes)
    assert read_all(row, channel) == (row, [row], [row])
    monkeypatch.setattr(codec, "MAX_RECONSTRUCTED_NODES", nodes - 1)
    raw = raw_line(row)
    for read in (lambda: codec.Decoder(channel).decode(row, len(raw)),
                 lambda: codec.decode_jsonl(raw, channel),
                 lambda: list(codec.iter_stream(BytesIO(raw), channel))):
        with pytest.raises(ValueError):
            read()


@pytest.mark.parametrize("candidate", [True, False])
@pytest.mark.parametrize("budget", ["bytes", "nodes"])
def test_rejection_precedes_copy_and_preserves_anchor(monkeypatch, channel, candidate, budget):
    original = anchor(channel)
    decoder = codec.Decoder(channel)
    decoder.decode(original, len(raw_line(original)))
    before = (decoder.anchor, decoder.anchor_hash, decoder.scope,
              decoder.rows_since_anchor, decoder.bytes_since_anchor)
    bad = anchor(channel, values=["😀"] * 40)
    if budget == "bytes":
        monkeypatch.setattr(codec, "MAX_RECORD_BYTES", len(raw_line(bad)))
    else:
        monkeypatch.setattr(codec, "MAX_RECONSTRUCTED_NODES", codec._measure_json(bad)[1] - 1)
    monkeypatch.setattr(codec.copy, "deepcopy", lambda *args: pytest.fail("copied rejected row"))
    monkeypatch.setattr(codec, "digest", lambda *args: pytest.fail("hashed rejected row"))
    with pytest.raises(ValueError, match="output budget"):
        decoder.decode(bad, len(raw_line(bad)), anchor_candidate=candidate)
    assert (decoder.anchor, decoder.anchor_hash, decoder.scope,
            decoder.rows_since_anchor, decoder.bytes_since_anchor) == before
    assert not decoder.last_was_anchor


@pytest.mark.parametrize("reader", ["list", "stream"])
def test_stream_measures_each_full_row_once(monkeypatch, channel, reader):
    row = anchor(channel, text="small")
    measure = codec._measure_json
    calls = []
    def counted(value):
        calls.append(value)
        return measure(value)
    monkeypatch.setattr(codec, "_measure_json", counted)
    raw = raw_line(row)
    result = (codec.decode_jsonl(raw, channel) if reader == "list"
              else list(codec.iter_stream(BytesIO(raw), channel)))
    assert result == [row]
    assert calls == [row]


def test_raw_line_limit_is_independent_of_canonical_size(monkeypatch, channel):
    row = {"x": 1}
    raw = b'{ "x" : 1 }\n'
    monkeypatch.setattr(codec, "MAX_RECORD_BYTES", len(raw) - 1)
    assert len(codec.canonical(row)) < codec.MAX_RECORD_BYTES
    for read in (lambda: codec.Decoder(channel).decode(row, len(raw)),
                 lambda: codec.decode_jsonl(raw, channel),
                 lambda: list(codec.iter_stream(BytesIO(raw), channel))):
        with pytest.raises(ValueError):
            read()


@pytest.mark.parametrize("reader", ["list", "stream"])
def test_stream_reuses_patch_measurement_and_charges_exact_output(monkeypatch, channel, reader):
    first = anchor(channel, text="first")
    second = anchor(channel, text="second")
    scope = codec._scope(channel, first)
    delta = {codec.MARKER: {
        "version": codec.VERSION, "channel": channel,
        "scope_sha256": codec.digest(scope), "anchor_sha256": codec.digest(first),
        "anchor_tick": codec._tick(first, channel), "record_tick": codec._tick(second, channel),
        "record_sha256": codec.digest(second), "patch": {"k": "v", "v": second},
    }}
    raw = raw_line(first) + raw_line(delta)
    limit = len(codec.canonical(first)) + len(codec.canonical(second))
    measure = codec._measure_json
    calls = []
    def counted(value):
        calls.append(value)
        return measure(value)
    monkeypatch.setattr(codec, "_measure_json", counted)
    def read(budget):
        if reader == "list":
            return codec.decode_jsonl(raw, channel, max_decoded_bytes=budget)
        return list(codec.iter_stream(BytesIO(raw), channel, max_decoded_bytes=budget))
    assert read(limit) == [first, second]
    assert calls == [first]
    with pytest.raises(ValueError):
        read(limit - 1)
