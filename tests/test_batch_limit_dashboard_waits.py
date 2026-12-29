"""Dashboard wait eligibility must not interrupt later telemetry."""
import pytest

from jev_factorio.backends.mock import MockBackend
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.dashboard import EventWriter, attach
from jev_factorio.jev_client import MockJevClient
from jev_factorio.wait_record_codec import MARKER, decode_jsonl, parse_json


def _record(tick, phase, *, model_call=False):
    return {
        "session_id": "test-session", "tick": tick,
        "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
        "status": "blocked", "reason": "stable " * 100, "action": "observe", "model_call": model_call,
        "decision": {"confidence": 0.1} if model_call else None,
        "persistent_recovery": {"phase": phase, "model_call": model_call},
        "state": {"tick": tick, "observations": ["stable" * 200] * 12},
    }


@pytest.mark.parametrize("phase", [["alternative_batch_limit_waiting"], {"unexpected": True}])
def test_malformed_phase_stays_full_and_later_wait_round_trips(tmp_path, phase):
    path = tmp_path / "events.jsonl"
    decision = _record(10, "alternative_batch_limit_waiting", model_call=True)
    malformed = _record(11, phase)
    wait = _record(12, "waiting_for_changed_game_evidence")
    with EventWriter(path) as writer:
        for record in (decision, malformed, wait):
            writer.emit("decision_recorded", 7, record=record)
        assert not writer.disabled

    raw = path.read_bytes()
    first, second, delta, finished = [parse_json(line) for line in raw.splitlines()]
    assert MARKER not in first and MARKER not in second
    assert first["data"]["record"] == decision
    assert second["data"]["record"] == malformed
    assert delta[MARKER]["anchor_tick"] == 11
    assert delta[MARKER]["record_tick"] == 12
    assert finished["kind"] == "run_finished"
    events = decode_jsonl(raw, "dashboard")
    records = [event["data"]["record"] for event in events if event["kind"] == "decision_recorded"]
    assert records == [decision, malformed, wait]


@pytest.mark.parametrize("phase", [["alternative_batch_limit_waiting"], {"unexpected": True}])
def test_attached_controller_projects_malformed_phase_and_keeps_later_waits(tmp_path, phase):
    path = tmp_path / "events.jsonl"
    decision = _record(10, "alternative_batch_limit_waiting", model_call=True)
    malformed = _record(11, phase)
    wait = _record(12, "waiting_for_changed_game_evidence")
    loop = HierarchicalLoop(MockBackend(), jev=MockJevClient(), target="bootstrap_mining", tick_seconds=0)
    records = iter((decision, malformed, wait))
    loop._record = lambda *args, **kwargs: next(records)

    with EventWriter(path) as writer:
        attach(loop, writer)
        projected = [loop._record(), loop._record()]
        loop._compact_next_record = True
        projected.append(loop._record())
        assert not writer.disabled

    assert projected[1]["persistent_recovery"]["phase"] == phase
    events = [parse_json(line) for line in path.read_bytes().splitlines()]
    decision_rows = [event["data"]["record"] for event in events if event["kind"] == "decision_recorded"]
    assert len(decision_rows) == 3
    decision_events = [event for event in events if event["kind"] == "decision_recorded"]
    assert all(MARKER not in event for event in decision_events[:2])
    assert decision_rows[1]["persistent_recovery"]["phase"] == "unknown"
    assert decision_rows[2]["persistent_recovery"]["phase"] == "waiting_for_changed_game_evidence"
    decoded = decode_jsonl(path.read_bytes(), "dashboard")
    decoded_records = [event["data"]["record"] for event in decoded if event["kind"] == "decision_recorded"]
    assert [record["tick"] for record in decoded_records] == [10, 11, 12]
    assert events[-1]["kind"] == "run_finished"
