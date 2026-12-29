"""Dashboard wait eligibility must not interrupt later telemetry."""
import pytest

from jev_factorio.dashboard import EventWriter
from jev_factorio.wait_record_codec import MARKER, decode_jsonl, parse_json


def _record(tick, phase, *, model_call=False):
    return {
        "session_id": "test-session", "tick": tick,
        "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
        "status": "blocked", "action": "observe", "model_call": model_call,
        "decision": {"confidence": 0.1} if model_call else None,
        "persistent_recovery": {"phase": phase, "model_call": model_call},
        "state": {"tick": tick, "observations": ["stable" * 200] * 12},
    }


@pytest.mark.parametrize("phase", [["alternative_batch_limit_waiting"], {"unexpected": True}])
def test_malformed_phase_stays_full_and_later_wait_round_trips(tmp_path, phase):
    path = tmp_path / "events.jsonl"
    decision = _record(10, "alternative_batch_limit_waiting", model_call=True)
    malformed = _record(11, phase)
    wait = _record(12, "alternative_batch_limit_waiting")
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
