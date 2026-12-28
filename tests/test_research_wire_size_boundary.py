"""Exercise the V1 inclusive wire limit, including the terminating LF."""
from datetime import datetime, timezone
import hashlib
import json
import uuid

import pytest

from jev_factorio import research_log as rl


LIMIT = 1_048_576
RUN_ID = "12345678-1234-4678-9234-567812345678"
UTC = "2026-09-21T00:00:00.000000Z"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def record(previous_hash, target_size):
    # Construct the documented envelope independently, with the expected
    # redacted payload and fixed-length hash field included in the measurement.
    event = {
        "schema": "jev-factorio.event.v1", "schema_version": 1,
        "run_id": RUN_ID, "sequence": 2, "event_type": "observation",
        "time": {"utc": UTC, "monotonic_ns": 7, "factorio_tick": None},
        "session_id": None, "correlation": {},
        "payload": {"text": "é😀", "password": "[REDACTED]", "padding": ""},
        "prev_hash": previous_hash,
    }
    baseline = len(canonical({**event, "event_hash": "sha256:" + "0" * 64}) + b"\n")
    event["payload"]["padding"] = "x" * (target_size - baseline)
    event["event_hash"] = "sha256:" + hashlib.sha256(canonical(event)).hexdigest()
    wire = canonical(event) + b"\n"
    assert len(wire) == target_size
    assert b"\\u00e9\\ud83d\\ude00" in wire
    return event, wire


def make_writer(tmp_path, monkeypatch):
    monkeypatch.setattr(rl.uuid, "uuid4", lambda: uuid.UUID(RUN_ID))
    return rl.ResearchLog(
        tmp_path / "run",
        rl.RunConfiguration(backend="mock", controller="hierarchical", policy="jev",
                            target="bootstrap_mining", mock_model=True),
        environ={}, monotonic_ns=lambda: 7,
        utc_now=lambda: datetime(2026, 9, 21, tzinfo=timezone.utc),
    )


@pytest.mark.parametrize("size", [LIMIT - 1, LIMIT, LIMIT + 1])
def test_public_writer_exact_wire_limit_and_seal(tmp_path, monkeypatch, size):
    writer = make_writer(tmp_path, monkeypatch)
    path = writer.run_dir / "events.jsonl"
    prefix = path.read_bytes()
    start = json.loads(prefix)
    expected, wire = record(start["event_hash"], size)
    payload = {**expected["payload"], "password": "private-value"}
    durable_calls = []
    original_write = rl._write_durable

    def observe_write(stream, data):
        durable_calls.append(data)
        return original_write(stream, data)

    monkeypatch.setattr(rl, "_write_durable", observe_write)
    if size <= LIMIT:
        result = writer.emit("observation", payload)
        assert result == expected
        assert durable_calls == [wire]
        assert path.read_bytes() == prefix + wire
        assert json.loads(wire) == result
    else:
        with pytest.raises(ValueError, match="size limit"):
            writer.emit("observation", payload)
        assert durable_calls == []
        assert path.read_bytes() == prefix

    small = writer.emit("observation", {"ok": True})
    assert small["sequence"] == (3 if size <= LIMIT else 2)
    assert small["prev_hash"] == (expected["event_hash"] if size <= LIMIT else start["event_hash"])
    writer.finish()
    result = rl.verify_run(writer.run_dir)
    assert result["complete"] is True
    assert result["event_count"] == (4 if size <= LIMIT else 3)
    seal = json.loads((writer.run_dir / "integrity.json").read_bytes())
    assert seal["final_event_hash"] == result["final_event_hash"]
    assert seal["event_count"] == result["event_count"]
    assert rl.verify_run(writer.run_dir, expected_final_hash=seal["final_event_hash"]) == result


def test_incomplete_reader_rejects_valid_overlong_record(tmp_path, monkeypatch):
    writer = make_writer(tmp_path, monkeypatch)
    path = writer.run_dir / "events.jsonl"
    prefix = path.read_bytes()
    _, wire = record(json.loads(prefix)["event_hash"], LIMIT + 1)
    writer.close()
    assert rl.verify_run(writer.run_dir, allow_incomplete=True)["complete"] is False
    path.write_bytes(prefix + wire)
    with pytest.raises(ValueError, match="size limit"):
        rl.verify_run(writer.run_dir, allow_incomplete=True)
