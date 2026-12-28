"""Typed plan parameter comparisons through sealed offline producer replay."""
import pytest

from jev_factorio.replay import replay_log
from test_replay418_regressions import _producer_run


@pytest.mark.parametrize(("plan_parameters", "prepared_parameters"), [
    ({"count": 1}, {"count": True}),
    ({"unit": 1}, {"unit": 1.0}),
    ({"items": [{"amount": 1}]}, {"items": [{"amount": True}]}),
    ({}, []),
    ([], {}),
    (False, {}),
    (0, {}),
    ("", {}),
])
def test_changed_or_malformed_parameters_cannot_verify(tmp_path, plan_parameters, prepared_parameters):
    path = _producer_run(
        tmp_path, "run", plan=True, parameters=prepared_parameters,
        plan_steps=[{"action": "mine", "parameters": plan_parameters}],
        verification_decision="d2", verification_origin="current_trace",
    )
    report = replay_log(path, format="research-v1")
    codes = {finding.code for finding in report.findings}
    assert report.integrity["status"] == "verified_source"
    assert report.status == "invalid"
    assert "plan_step_mismatch" in codes
    action = report.decisions[0]["actions"][0]
    assert action["preparation_valid"] is False
    assert action["acknowledgment"] == "unknown"
    assert action["verified"] is None
    assert "invalid_action_reference" in codes


@pytest.mark.parametrize("step", [
    {"action": "mine"},
    {"action": "mine", "parameters": None},
    {"action": "mine", "parameters": {}},
    {"action": "mine", "parameters": {"a": 1, "b": {"x": [True, 2.0], "y": None}}},
])
def test_valid_defaults_and_reordered_keys_allow_delayed_verification(tmp_path, step):
    parameters = ({"b": {"y": None, "x": [True, 2.0]}, "a": 1}
                  if step.get("parameters") else {})
    path = _producer_run(
        tmp_path, "run", plan=True, parameters=parameters, plan_steps=[step],
        verification_decision="d2", verification_origin="current_trace",
    )
    report = replay_log(path, format="research-v1")
    assert report.integrity["status"] == "verified_source"
    assert report.status == "incomplete", report.to_dict()["findings"]
    assert not any(f.code in {"plan_step_mismatch", "invalid_action_reference"} for f in report.findings)
    action = report.decisions[0]["actions"][0]
    assert action["preparation_valid"] is True
    assert action["acknowledgment"] == "returned"
    assert action["verified"] is True
