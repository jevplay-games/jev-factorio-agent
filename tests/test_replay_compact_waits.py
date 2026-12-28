"""Offline replay of real gameplay wait codec output."""
import hashlib
import json

import pytest

from jev_factorio import wait_record_codec as codec
from jev_factorio.replay import replay_log


def row(tick, session="one"):
    return {
        "controller": "hierarchical", "schema_version": 2,
        "session_id": session, "process_id": 5,
        "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
        "state": {"tick": tick, "facts": ["ore"] * 1200},
        "after_state": {"tick": tick, "facts": ["ore"] * 1200},
        "action": "observe", "outcome": {"receipt": tick}, "verified": False,
        "decision": {"plan_id": "wait", "source": "jev", "answers": {"pick": "wait"},
                     "questions": {"pick": "plan"},
                     "state": {"candidate_plans": {"wait": {"name": "wait"}}}},
        "receipt": {"id": tick},
    }


def encode(rows):
    encoder = codec.Encoder("gameplay")
    lines = []
    for index, item in enumerate(rows):
        prepared = encoder.prepare(item, wait=index > 0)
        line = codec.encode_line(prepared)
        encoder.commit(prepared, len(line))
        lines.append(line)
    return lines


def write(tmp_path, name, lines):
    path = tmp_path / name
    path.write_bytes(b"".join(lines))
    return path


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_compact_matches_full_with_fresh_session_anchor(tmp_path, mode):
    rows = [row(1), row(2), row(3, "two"), row(4, "two")]
    lines = encode(rows)
    assert [codec.MARKER in json.loads(line) for line in lines] == [False, True, False, True]
    compact = replay_log(write(tmp_path, "compact", lines), format=mode)
    full = replay_log(write(tmp_path, "full", [codec.canonical(r) + b"\n" for r in rows]), format=mode)
    assert compact.status == full.status == "incomplete"
    assert compact.integrity["status"] == "unverified_legacy"
    assert compact.integrity["input_sha256"] == hashlib.sha256(b"".join(lines)).hexdigest()
    assert compact.decisions == full.decisions
    assert compact.events == full.events
    for i, frame in enumerate(compact.decisions):
        assert frame["record_locator"] == {"line": i + 1}
        assert frame["observations"]["before"] == rows[i]["state"]
        assert frame["selection"] == rows[i]["decision"]
        assert frame["record"]["receipt"] == rows[i]["receipt"]
        assert frame["dispatch"]["outcome"] == rows[i]["outcome"]


@pytest.mark.parametrize("case", ["missing", "corrupt", "expired_rows", "expired_bytes"])
def test_invalid_delta_stops_with_sanitized_line_error(tmp_path, case):
    lines = encode([row(1), row(2)])
    if case == "missing":
        lines = lines[1:]
        expected_line = 1
    elif case == "corrupt":
        item = json.loads(lines[1])
        item[codec.MARKER]["record_sha256"] = "secret-token"
        lines[1] = codec.canonical(item) + b"\n"
        expected_line = 2
    elif case == "expired_rows":
        lines = [lines[0]] + [lines[1]] * (codec.MAX_REFERENCE_ROWS + 1)
        expected_line = codec.MAX_REFERENCE_ROWS + 2
    else:
        # Physical whitespace counts even though it is absent from parsed JSON.
        lines[0] = lines[0][:-1] + b" " * codec.MAX_REFERENCE_BYTES + b"\n"
        expected_line = 2
    report = replay_log(write(tmp_path, case, lines))
    assert report.status == "invalid"
    finding = next(f for f in report.findings if f.code == "invalid_wait_record")
    assert finding.line == expected_line
    assert "secret-token" not in finding.message
    assert len(report.decisions) == expected_line - 1


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize("value", [None, [], "secret-token", 42, False])
def test_non_object_patch_stops_with_sanitized_line_error(tmp_path, mode, value):
    lines = encode([row(1), row(2)])
    item = json.loads(lines[1])
    item[codec.MARKER]["patch"] = {"k": "v", "v": value}
    lines[1] = codec.canonical(item) + b"\n"

    report = replay_log(write(tmp_path, "non-object", lines), format=mode)

    assert report.status == "invalid"
    finding = next(f for f in report.findings if f.code == "invalid_wait_record")
    assert finding.line == 2
    assert "secret-token" not in finding.message
    assert len(report.decisions) == 1
    assert report.decisions[0]["record_locator"] == {"line": 1}


def test_reconstructed_stream_limit_is_separate_from_raw_limit(tmp_path):
    rows = [row(1), row(2), row(3)]
    lines = encode(rows)
    assert len(b"".join(lines)) < sum(len(codec.canonical(r)) for r in rows)
    limit = len(b"".join(lines)) + 10
    report = replay_log(write(tmp_path, "limited", lines), max_input_bytes=limit)
    assert report.status == "invalid"
    assert any(f.code == "reconstructed_limit" and f.line == 2 for f in report.findings)
    assert len(report.decisions) == 1


def test_decoder_per_record_expansion_limit_stops_replay(tmp_path, monkeypatch):
    lines = encode([row(1), row(2)])
    # Let the anchor through, then constrain the codec's reconstruction budget.
    original_measure = codec._measure_patch
    def limited_measure(*args, **kwargs):
        monkeypatch.setattr(codec, "MAX_RECORD_BYTES", 100)
        return original_measure(*args, **kwargs)
    monkeypatch.setattr(codec, "_measure_patch", limited_measure)
    report = replay_log(write(tmp_path, "expanded", lines))
    assert report.status == "invalid"
    assert any(f.code == "invalid_wait_record" and f.line == 2 for f in report.findings)
    assert len(report.decisions) == 1


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_deep_full_record_is_replayed_but_cannot_anchor_delta(tmp_path, mode):
    lines = encode([row(1), row(2)])
    deep = row(3)
    payload = "leaf"
    for _ in range(70):
        payload = [payload]
    deep["state"]["payload"] = payload
    full = json.dumps(deep, separators=(",", ":")).encode() + b"\n"

    report = replay_log(write(tmp_path, "deep", [lines[0], full, lines[1]]), format=mode)

    assert [frame["record"] for frame in report.decisions] == [row(1), deep]
    assert any(f.code == "invalid_wait_record" and f.line == 3 for f in report.findings)


def test_deep_full_record_counts_canonical_bytes_toward_limit(tmp_path):
    deep = row(1)
    payload = "é" * 5000
    for _ in range(70):
        payload = [payload]
    deep["state"]["payload"] = payload
    full = json.dumps(deep, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    report = replay_log(write(tmp_path, "deep-limit", [full]), max_input_bytes=len(full) + 1)

    assert any(f.code == "reconstructed_limit" and f.line == 1 for f in report.findings)
    assert not report.decisions


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_reconstructed_marker_stops_replay_even_with_matching_hash(tmp_path, mode):
    lines = encode([row(1), row(2), row(3)])
    wire = json.loads(lines[1])
    replacement = {**row(2), codec.MARKER: {"nested": "secret-token"}}
    wire[codec.MARKER]["patch"] = {"k": "v", "v": replacement}
    wire[codec.MARKER]["record_sha256"] = codec.digest(replacement)
    lines[1] = codec.canonical(wire) + b"\n"

    report = replay_log(write(tmp_path, "nested", lines), format=mode)

    assert report.status == "invalid"
    finding = next(f for f in report.findings if f.code == "invalid_wait_record")
    assert finding.line == 2
    assert "secret-token" not in finding.message
    assert [frame["record"] for frame in report.decisions] == [row(1)]
