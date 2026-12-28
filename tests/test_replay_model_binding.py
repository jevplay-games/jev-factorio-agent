"""Model response identity binding in genuine sealed mock traces."""
import copy
import json

import pytest

from jev_factorio.backends.mock import MockBackend
from jev_factorio.causal_trace import CausalTrace
from jev_factorio.jev_client import MockJevClient
from jev_factorio.replay import replay_log
from jev_factorio.research_log import ResearchLog, RunConfiguration, canonical_bytes
from test_replay418_regressions import _reseal_manifest


def capture(tmp_path, *, error=False):
    path = tmp_path / "run"
    backend = MockBackend()
    client = MockJevClient()
    if error:
        def fail(*args, **kwargs):
            raise ValueError("mock failure")
        client.evaluate = fail
    with ResearchLog(path, RunConfiguration("mock", "flat", "jev"), environ={}) as sink:
        trace = CausalTrace(sink, "flat")
        trace.begin_step()
        trace.observe(backend, "first")
        trace.observe(backend, "before_decision")
        if error:
            with pytest.raises(ValueError):
                trace.client(client).evaluate({}, {})
        else:
            trace.client(client).evaluate({}, {})
        trace.emit("decision", {"model_called": True, "action": "idle"})
        trace.emit("step_finished", {})
    return path


def rewrite(path, change):
    events_file = path / "events.jsonl"
    rows = [json.loads(line) for line in events_file.read_text().splitlines()]
    change(rows)
    for index, row in enumerate(rows, 1):
        row["sequence"] = index
    events_file.write_bytes(b"".join(canonical_bytes(row) + b"\n" for row in rows))
    _reseal_manifest(path, json.loads((path / "manifest.json").read_text()))


def get(rows, kind):
    return next(row for row in rows if row["event_type"] == kind)


def audit(path):
    report = replay_log(path, format="research-v1")
    assert report.integrity["status"] == "verified_source"
    call = report.decisions[0]["model_calls"][0]
    return report, call, {finding.code for finding in report.findings}


@pytest.mark.parametrize("error", [False, True])
def test_matched_response_is_available(tmp_path, error):
    report, call, codes = audit(capture(tmp_path, error=error))
    assert report.status == "incomplete", codes
    assert call["response"]["payload"]["status"] == ("error" if error else "ok")
    assert "invalid_model_reference" not in codes


@pytest.mark.parametrize("identity", ["observation", "session"])
@pytest.mark.parametrize("error", [False, True])
def test_conflicting_response_is_not_available(tmp_path, identity, error):
    path = capture(tmp_path, error=error)
    def change(rows):
        response = get(rows, "model_response")
        if identity == "observation":
            observations = [row for row in rows if row["event_type"] == "observation"]
            response["payload"]["observation_id"] = observations[0]["payload"]["observation_id"]
        else:
            response["payload"]["session_id"] = response["session_id"] = "another-session"
    rewrite(path, change)
    report, call, codes = audit(path)
    assert report.status == "invalid"
    assert f"model_{identity}_conflict" in codes
    assert "invalid_model_reference" in codes
    assert "unfinished_model_call" not in codes
    assert call["response"] is None


@pytest.mark.parametrize("identity", ["observation", "session"])
@pytest.mark.parametrize("side", ["model_request", "model_response"])
def test_absent_optional_identity_is_reported_as_unknown(tmp_path, identity, side):
    path = capture(tmp_path)
    def change(rows):
        event = get(rows, side)
        event["payload"][f"{identity}_id"] = None
        if identity == "session":
            event["session_id"] = None
    rewrite(path, change)
    report, call, codes = audit(path)
    assert report.status == "incomplete", codes
    assert f"unknown_model_{identity}" in codes
    assert call["response"] is not None


def test_incomplete_request_has_no_response(tmp_path):
    path = capture(tmp_path)
    def change(rows):
        rows[:] = [row for row in rows if row["event_type"] not in {"model_response", "decision"}]
    rewrite(path, change)
    report, call, codes = audit(path)
    assert report.status == "incomplete", codes
    assert "unfinished_model_call" in codes
    assert call["response"] is None


@pytest.mark.parametrize("side", ["model_request", "model_response"])
def test_payload_session_conflict_with_null_envelope(tmp_path, side):
    path = capture(tmp_path)
    def change(rows):
        event = get(rows, side)
        event["session_id"] = None
        event["payload"]["session_id"] = "another-session"
    rewrite(path, change)
    report, call, codes = audit(path)
    assert report.status == "invalid"
    assert "model_session_conflict" in codes
    assert "invalid_model_reference" in codes
    assert "unfinished_model_call" not in codes
    assert call["response"] is None


@pytest.mark.parametrize("first", ["matching", "observation", "context", "decision"])
def test_duplicate_responses_make_call_unavailable(tmp_path, first):
    path = capture(tmp_path)
    def change(rows):
        response = get(rows, "model_response")
        duplicate = copy.deepcopy(response)
        if first == "observation":
            response["payload"]["observation_id"] = get(rows, "observation")["payload"]["observation_id"]
        elif first == "context":
            response["payload"]["session_id"] = "another-session"
        elif first == "decision":
            response["payload"]["decision_id"] = "another-decision"
            response["correlation"]["decision_id"] = "another-decision"
        rows.insert(rows.index(response) + 1, duplicate)
    rewrite(path, change)
    report, call, codes = audit(path)
    assert report.status == "invalid"
    assert "duplicate_model_result" in codes
    assert "invalid_model_reference" in codes
    assert "unfinished_model_call" not in codes
    assert call["response"] is None


@pytest.mark.parametrize("side", ["model_request", "model_response"])
def test_payload_session_with_null_envelope_can_match(tmp_path, side):
    path = capture(tmp_path)
    rewrite(path, lambda rows: get(rows, side).__setitem__("session_id", None))
    report, call, codes = audit(path)
    assert report.status == "incomplete", codes
    assert "unknown_model_session" not in codes
    assert call["response"] is not None


def test_invalid_payload_session_is_not_accepted(tmp_path):
    path = capture(tmp_path)
    def change(rows):
        response = get(rows, "model_response")
        response["session_id"] = None
        response["payload"]["session_id"] = ["invalid"]
    rewrite(path, change)
    report, call, codes = audit(path)
    assert report.status == "invalid"
    assert "invalid_causal_identity" in codes
    assert "invalid_model_reference" in codes
    assert "unfinished_model_call" not in codes
    assert call["response"] is None


def test_later_context_conflict_revokes_accepted_response(tmp_path):
    path = capture(tmp_path)
    def change(rows):
        response = get(rows, "model_response")
        duplicate = copy.deepcopy(response)
        duplicate["payload"]["session_id"] = "another-session"
        rows.insert(rows.index(response) + 1, duplicate)
    rewrite(path, change)
    report, call, codes = audit(path)
    assert report.status == "invalid"
    assert {"context_conflict", "duplicate_model_result", "invalid_model_reference"} <= codes
    assert "unfinished_model_call" not in codes
    assert call["response"] is None
