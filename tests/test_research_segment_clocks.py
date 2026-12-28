"""Offline proposed-format segment clock validation with rebuilt chains."""
import hashlib
import json

import pytest

from jev_factorio.research_events import EvidenceError, read_run
from jev_factorio.research_evaluation import evaluate_run


def _hash(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _capture(path, records):
    manifest = {
        "schema_version": 1, "run_id": "run", "session_id": "session",
        "controller": "controller", "policy": "policy", "target": "target",
        "backend": "mock", "git": {"commit": "a" * 40, "dirty": False}, "world": {},
    }
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    previous = None
    events = []
    for sequence, (kind, segment, clock, payload, wall) in enumerate(records, 1):
        payload = dict(payload)
        if sequence == 1:
            payload["manifest_sha256"] = _hash(manifest)
        event = {
            "schema": "jev-factorio.event.v1", "run_id": "run", "sequence": sequence,
            "segment_id": segment, "event_type": kind,
            "time": {"utc": wall, "monotonic_ns": clock}, "correlation": {},
            "payload": payload, "prev_hash": previous,
        }
        previous = event["event_hash"] = _hash(event)
        events.append(event)
    (path / "events.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
    return events


UTC = "2026-01-01T00:00:00+00:00"
PROVENANCE = {"git": {"commit": "a" * 40, "dirty": False},
              "controller": "controller", "policy": "policy", "target": "target",
              "requested_model": None}


def _event(kind, segment, clock, payload=None, wall=UTC):
    if kind == "run_finished" and payload is None:
        payload = {"status": "completed"}
    return kind, segment, clock, payload or {}, wall


@pytest.mark.parametrize("reader", [read_run, evaluate_run])
def test_recovered_clock_regression_rejected(tmp_path, reader):
    _capture(tmp_path, [_event("run_started", "one", 10),
                        _event("checkpoint_written", "one", 9),
                        _event("run_finished", "one", 20)])
    with pytest.raises(EvidenceError, match="monotonic"):
        reader(tmp_path)


@pytest.mark.parametrize("reader", [read_run, evaluate_run])
def test_equal_times_and_restart_at_zero_are_allowed(tmp_path, reader):
    events = _capture(tmp_path, [_event("run_started", "one", 10),
                                  _event("checkpoint_written", "one", 10),
                                  _event("segment_started", "two", 0, {"provenance": PROVENANCE}),
                                  _event("run_finished", "two", 0)])
    result = reader(tmp_path)
    assert result.integrity["head_hash"] == events[-1]["event_hash"]
    if reader is evaluate_run:
        assert result.summary["segments"] == 2


@pytest.mark.parametrize("reader", [read_run, evaluate_run])
def test_regression_after_restart_rejected(tmp_path, reader):
    _capture(tmp_path, [_event("run_started", "one", 50),
                        _event("segment_started", "two", 0, {"provenance": PROVENANCE}),
                        _event("checkpoint_written", "two", 5),
                        _event("checkpoint_written", "two", 4),
                        _event("run_finished", "two", 8)])
    with pytest.raises(EvidenceError, match="monotonic"):
        reader(tmp_path)


def test_restart_still_requires_provenance_in_reducer(tmp_path):
    _capture(tmp_path, [_event("run_started", "one", 10),
                        _event("segment_started", "two", 0),
                        _event("run_finished", "two", 1)])
    assert read_run(tmp_path).integrity["valid"]
    with pytest.raises(EvidenceError, match="Segment transition"):
        evaluate_run(tmp_path)


def test_utc_regression_still_warns(tmp_path):
    _capture(tmp_path, [_event("run_started", "one", 1),
                        _event("run_finished", "one", 2, wall="2025-01-01T00:00:00+00:00")])
    result = evaluate_run(tmp_path)
    assert result.summary["wall_elapsed_seconds"] is None
    assert "wall_clock_regressed" in result.summary["warnings"]
