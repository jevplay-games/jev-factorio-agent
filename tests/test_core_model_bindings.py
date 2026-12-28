"""Model response attribution in sealed logging-core evidence."""
import pytest

from jev_factorio.research_evaluation import evaluate_run
from jev_factorio.research_events import EvidenceError
from jev_factorio.research_log import ResearchLog, RunConfiguration


IDENTITY = {"trace_id": "trace", "decision_id": "decision", "model_call_id": "call"}
BINDINGS = {"session_id": "session", "observation_id": "observation",
            "requested_model": "alias"}


def make_run(path, request=None, response=None, *, status="ok", include_response=True):
    config = RunConfiguration(backend="mock", controller="flat", policy="jev",
                              target="bootstrap_mining", mock_model=True,
                              requested_model="alias")
    request = BINDINGS if request is None else request
    response = BINDINGS if response is None else response
    with ResearchLog(path, config, environ={}) as log:
        log.emit("step_started", IDENTITY)
        log.emit("model_request", {**IDENTITY, **request})
        if include_response:
            log.emit("model_response", {**IDENTITY, **response, "status": status,
                                        "resolved_model": "provider-model-v2",
                                        "duration_ns": 12000000,
                                        "usage": {"input_tokens": 7, "output_tokens": 3}})
        log.emit("step_finished", IDENTITY)
    return path


@pytest.mark.parametrize("field", ["session_id", "observation_id", "requested_model"])
@pytest.mark.parametrize("status", ["ok", "error"])
def test_changed_explicit_binding_rejected_even_for_mixed_treatments(tmp_path, field, status):
    response = {**BINDINGS, field: "different"}
    path = make_run(tmp_path / "run", response=response, status=status)
    with pytest.raises(EvidenceError, match="model response changes.*identity"):
        evaluate_run(path, allow_mixed_treatments=True)


@pytest.mark.parametrize("status", ["ok", "error"])
def test_matching_bindings_and_distinct_resolved_alias(tmp_path, status):
    result = evaluate_run(make_run(tmp_path / "run", status=status))
    call, = result.tables["model_calls"]
    assert (call["status"], call["requested_model"], call["resolved_model"]) == (
        status, "alias", "provider-model-v2")
    assert (call["input_tokens"], call["output_tokens"], call["duration_ms"]) == (7, 3, 12)
    assert result.summary["provider_errors"] == (status == "error")


@pytest.mark.parametrize("field", list(BINDINGS))
@pytest.mark.parametrize("missing_from", ["request", "response"])
def test_missing_optional_binding_is_unknown(tmp_path, field, missing_from):
    request, response = dict(BINDINGS), dict(BINDINGS)
    (request if missing_from == "request" else response).pop(field)
    result = evaluate_run(make_run(tmp_path / "run", request=request, response=response),
                          allow_mixed_treatments=True)
    call, = result.tables["model_calls"]
    assert call["status"] == "ok"
    assert call["requested_model"] == request.get("requested_model")


@pytest.mark.parametrize("value", [1, True, "", [], {}])
@pytest.mark.parametrize("side", ["request", "response", "pending"])
def test_invalid_observation_identity_rejected(tmp_path, value, side):
    request, response = dict(BINDINGS), dict(BINDINGS)
    if side in {"request", "pending"}:
        request["observation_id"] = value
        response["observation_id"] = True if value == 1 else None
    else:
        request["observation_id"] = None
        response["observation_id"] = value
    path = make_run(tmp_path / "run", request, response, include_response=side != "pending")
    with pytest.raises(EvidenceError, match="observation_id must be a nonempty string"):
        evaluate_run(path, allow_mixed_treatments=True)


@pytest.mark.parametrize("value", [1, True, "", [], {}])
def test_invalid_response_requested_model_rejected_when_request_missing(tmp_path, value):
    request = {**BINDINGS, "requested_model": None}
    response = {**BINDINGS, "requested_model": value}
    path = make_run(tmp_path / "run", request, response)
    with pytest.raises(EvidenceError, match="requested_model must be a nonempty string"):
        evaluate_run(path, allow_mixed_treatments=True)


def test_incomplete_call_remains_pending_and_unknown(tmp_path):
    result = evaluate_run(make_run(tmp_path / "run", include_response=False))
    call, = result.tables["model_calls"]
    assert call["status"] == "pending"
    assert all(call[field] is None for field in ("response_sequence", "resolved_model",
                                                  "duration_ms", "input_tokens", "output_tokens"))
    assert result.summary["input_tokens"] is None
    assert "unresolved_model_requests" in result.summary["warnings"]


@pytest.mark.parametrize("field", ["session_id", "observation_id", "decision_id"])
@pytest.mark.parametrize("side,status", [
    ("request", "ok"), ("response", "ok"), ("response", "error"), ("pending", "ok"),
])
def test_provider_identity_must_match_event(tmp_path, side, field, status):
    event = {**BINDINGS, "provider_identity": {field: "different"}}
    path = make_run(tmp_path / "run", status=status, include_response=side != "pending",
                    **{"request" if side == "pending" else side: event})
    with pytest.raises(EvidenceError, match=field):
        evaluate_run(path, allow_mixed_treatments=True)


@pytest.mark.parametrize("status", ["ok", "error"])
@pytest.mark.parametrize("field", ["session_id", "observation_id"])
@pytest.mark.parametrize("source", ["both_nested", "request_nested", "response_nested"])
def test_provider_identity_binds_across_events(tmp_path, field, source, status):
    request = {"requested_model": "alias"}
    response = {}
    if source == "response_nested":
        request[field] = "first"
    else:
        request["provider_identity"] = {field: "first"}
    if source == "request_nested":
        response[field] = "second"
    else:
        response["provider_identity"] = {field: "second"}
    path = make_run(tmp_path / "run", request, response, status=status)
    with pytest.raises(EvidenceError, match=f"model response changes {field} identity"):
        evaluate_run(path, allow_mixed_treatments=True)


@pytest.mark.parametrize("provider", [[], {"session_id": False}, {"observation_id": " "}])
def test_invalid_pending_provider_identity(tmp_path, provider):
    path = make_run(tmp_path / "run", request={"provider_identity": provider},
                    include_response=False)
    with pytest.raises(EvidenceError, match="provider_identity"):
        evaluate_run(path, allow_mixed_treatments=True)


def test_provider_session_with_missing_top_level_and_null_response_ids(tmp_path):
    request = {"requested_model": "alias", "provider_identity": {"session_id": "session"}}
    response = {"provider_identity": {"session_id": None, "observation_id": None}}
    result = evaluate_run(make_run(tmp_path / "run", request, response))
    assert result.summary["session_id"] == "session"
    call, = result.tables["model_calls"]
    assert (call["input_tokens"], call["duration_ms"]) == (7, 12)
