import pytest

from jev_factorio.telemetry import make_attempt, validate_attempt, validate_phase


AT = "2026-01-01T00:00:00+00:00"
BAD_SECONDS = [10**400, -(10**400), True, False, float("nan"), float("inf"),
               float("-inf"), -0.01, "1", [], {}]
BAD_WORDS = [[], {}, True, 1, None, "unknown"]


def event(stage="dispatch", status="failed"):
    return {"stage": stage, "status": status, "at_utc": AT,
            "seconds": None if status == "started" else 0.0,
            "error_code": "timeout" if status == "failed" else None}


def attempt(*, legacy=False):
    plan = {"id": "supply-lab", "steps": [{"action": "factory_insert", "parameters": {
        "role": "utility:lab", "item": "science", "quantity": 20, "receipt": "transfer:1"}}]}
    result = make_attempt("session", "bootstrap_mining", plan, 0, {"started_tick": 100},
                          process_id=None if legacy else "a" * 32, unit_number=7)
    result["dispatch_phases"] = {"dispatch": event()}
    result["observation_error"] = event("observe")
    return result


def finished_attempt(*, legacy=False):
    return {**attempt(legacy=legacy), "outcome": "verified", "finished_tick": 110,
            "finished_at_utc": AT, "latency_seconds": None if legacy else 1.5}


@pytest.mark.parametrize("value", BAD_SECONDS)
@pytest.mark.parametrize("location", ["standalone", "dispatch", "observation", "latency"])
def test_bad_seconds_raise_value_error(value, location):
    current = finished_attempt()
    if location == "standalone":
        phase = event()
    elif location == "dispatch":
        phase = current["dispatch_phases"]["dispatch"]
    elif location == "observation":
        phase = current["observation_error"]
    else:
        current["latency_seconds"] = value
        phase = None
    if phase is not None:
        phase["seconds"] = value
    with pytest.raises(ValueError):
        if location == "standalone":
            validate_phase(phase)
        else:
            validate_attempt(current, finished=True)


@pytest.mark.parametrize("field", ["stage", "status", "error_code"])
@pytest.mark.parametrize("value", BAD_WORDS)
@pytest.mark.parametrize("location", ["standalone", "dispatch", "observation"])
def test_bad_phase_vocabulary_raises_value_error(field, value, location):
    current = attempt()
    phase = (event() if location == "standalone" else
             current["dispatch_phases"]["dispatch"] if location == "dispatch" else
             current["observation_error"])
    phase[field] = value
    with pytest.raises(ValueError):
        if location == "standalone":
            validate_phase(phase)
        else:
            validate_attempt(current)


def test_valid_timing_and_recovery_remain_accepted():
    validate_phase(event(status="started"))
    validate_phase(event(status="returned"))
    current = finished_attempt()
    current["latency_seconds"] = 0
    current["dispatch_phases"]["dispatch"] = event(status="started")
    validate_attempt(current, finished=True)
    current["latency_seconds"] = None  # A later process verified the attempt.
    validate_attempt(current, finished=True)
    validate_attempt(finished_attempt(legacy=True), finished=True)


def test_timing_contract_and_receipt_remain_strict():
    current = finished_attempt(legacy=True)
    current["latency_seconds"] = 0
    with pytest.raises(ValueError):
        validate_attempt(current, finished=True)
    for status, seconds in [("started", 0), ("returned", None), ("failed", None)]:
        phase = event(status=status)
        phase["seconds"] = seconds
        with pytest.raises(ValueError):
            validate_phase(phase)
    current = attempt()
    current["receipt"] = []
    with pytest.raises(ValueError):
        validate_attempt(current)
