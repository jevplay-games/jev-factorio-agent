"""Gameplay evaluation preserves evidence across lossless persistent-wait rows."""
import copy
import json

import pytest

from jev_factorio.evaluation import summarize
from jev_factorio.wait_record_codec import Encoder, MARKER, encode_line, persistent_wait


def _capture(case):
    attempt = {
        "id": "a" * 32, "origin": "new", "action": "factory_insert",
        "plan_id": "plan-1", "step_index": 0, "step_sha256": "b" * 64,
        "started_tick": 10, "started_at_utc": "2026-01-01T00:00:00+00:00",
        "process_id": "c" * 32, "expected_unit_number": 7, "receipt": "receipt-1",
        "dispatch_phases": {}, "observation_error": None,
    }
    completed = {**attempt, "outcome": "verified", "finished_tick": 50,
                 "finished_at_utc": "2026-01-01T00:00:04+00:00",
                 "latency_seconds": 4.0}
    base = {
        "schema_version": 2, "controller": "hierarchical", "session_id": "synthetic",
        "world_kind": "mock", "target": "bootstrap_mining", "policy": "jev",
        "requested_model": "requested", "process_id": "c" * 32,
        "code_revision": {"commit": "d" * 40, "source_sha256": "e" * 64},
        "status": "running", "reason": None, "model_call": False,
        "usage": None, "resolved_model": None, "attempt": attempt,
        "attempt_outcomes": [], "completed_goals": {},
        "observation_context": {"facts": ["synthetic factory evidence"] * 300},
    }

    def row(tick, count):
        record = copy.deepcopy(base)
        state = {"tick": tick, "factory": {"produced": {"iron-plate": count}}}
        record.update(tick=tick, state=copy.deepcopy(state), after_state=copy.deepcopy(state))
        return record

    first = row(10, 100)
    first.update(model_call=True, usage={"input_tokens": 123}, resolved_model="model-1",
                 action="factory_insert")
    waits = []
    for tick, count in [(20, 102), (30, 104), (40, 106)]:
        wait = row(tick, count)
        wait.update(status="blocked", action="observe",
                    persistent_recovery={"phase": "waiting_for_changed_game_evidence"})
        waits.append(wait)
    if case == "missing":
        del waits[1]["state"]["factory"]["produced"]
        del waits[1]["after_state"]["factory"]["produced"]
    if case == "regression":
        for field in ("state", "after_state"):
            waits[1][field]["factory"]["produced"]["iron-plate"] = 101
    last = row(50, 110)
    last.update(status="completed", reason="goal reached", action="verify", attempt=None,
                attempt_outcomes=[completed], completed_goals={"bootstrap": True})
    return [first, *waits, last]


def _write_captures(tmp_path, rows):
    ordinary = tmp_path / "ordinary.jsonl"
    compact = tmp_path / "compact.jsonl"
    ordinary.write_text("".join(json.dumps(row) + "\n" for row in rows))
    encoder = Encoder("gameplay")
    with compact.open("wb") as stream:
        for row in rows:
            prepared = encoder.prepare(row, wait=persistent_wait(row, "gameplay"))
            line = encode_line(prepared)
            assert stream.write(line) == len(line)
            encoder.commit(prepared, len(line))
    physical = [json.loads(line) for line in compact.read_bytes().splitlines()]
    assert all(MARKER in physical[index] for index in (1, 2, 3))
    return ordinary, compact, physical


@pytest.mark.parametrize("case", ["continuous", "missing", "regression"])
def test_wait_deltas_preserve_complete_gameplay_evaluation(tmp_path, case):
    ordinary, compact, _ = _write_captures(tmp_path, _capture(case))
    full_summary = summarize(ordinary)
    assert summarize(compact) == full_summary
    assert full_summary == {
        "session_id": "synthetic", "world_kind": "mock", "target": "bootstrap_mining",
        "policy": "jev", "evidence_class": "synthetic", "terminal_status": "completed",
        "terminal_reason": "goal reached", "records": 5, "model_calls": 1,
        "verified_actions": 1, "identified_verified_actions": 1, "verified_waits": 0,
        "identified_attempts": 1, "legacy_records_present": False,
        "attempt_count_scope": "Unique IDs present in log, including carried checkpoint outcomes; not a full-campaign total",
        "legacy_verified_action_records": 0, "verification_latency_seconds": [4.0],
        "unknown_verification_latencies": 0,
        "observed_production_delta": {"iron-plate": 10} if case == "continuous" else None,
        "milestones": {"bootstrap": True}, "native_victory_event_observed": False,
        "input_tokens": 123, "token_usage_complete": True, "models": ["model-1"],
    }


@pytest.mark.parametrize("damage", ["missing_anchor", "damaged_patch"])
def test_evaluation_rejects_unreconstructable_wait(tmp_path, damage):
    _, compact, physical = _write_captures(tmp_path, _capture("continuous"))
    if damage == "missing_anchor":
        physical.pop(0)
    else:
        physical[2][MARKER]["patch"] = {"k": "invalid"}
    compact.write_text("".join(json.dumps(row) + "\n" for row in physical))
    with pytest.raises(ValueError, match="unreconstructable"):
        summarize(compact)
