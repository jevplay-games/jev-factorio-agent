"""Compare cleaning work and sealed artifacts against the prior two-pass walk."""

import sys
from datetime import datetime, timezone
from itertools import count
from uuid import UUID

import pytest

from jev_factorio import research_log as rl


ENVIRONMENT = {"TYPESAFE_API_KEY": "fixture-private-value"}


@pytest.fixture
def observation():
    recipe = {"name": "iron-gear-wheel", "ingredients": [{"iron-plate": 2}]}
    deep = {"offset": -0.0, "label": "furnace \u00e9"}
    for _ in range(96):
        deep = [deep]
    return {
        "factorio_tick": 12000,
        "snapshot": {
            "inventory": {"iron-plate": 128, "copper-plate": 64},
            "entities": [
                {
                    "unit_number": index + 1,
                    "position": {"x": index % 16, "y": index // 16},
                    "recipe": recipe,
                    "input": {"iron-plate": index % 8},
                    "output": {"iron-gear-wheel": index % 4},
                    "working": index % 2 == 0,
                }
                for index in range(384)
            ],
            "history": [deep, deep],
        },
        "diagnostics": {
            "message": "provider returned fixture-private-value",
            "endpoint": "https://example.invalid/observation",
            "authorization": {"nested": [recipe, deep]},
        },
    }


def _copy_redacted(redactor, value):
    if type(value) is str:
        return redactor.text(value)
    if type(value) is list:
        return [_copy_redacted(redactor, item) for item in value]
    if type(value) is dict:
        result = {}
        for key, item in value.items():
            safe_key = redactor.text(key)
            if safe_key in result:
                raise ValueError("Redaction produced duplicate evidence keys")
            result[safe_key] = (rl.REDACTED if rl._SENSITIVE.search(key)
                                else _copy_redacted(redactor, item))
        return result
    return value


def _two_pass_clean(redactor, value):
    rl._json_value(value)
    return _copy_redacted(redactor, value)


def _count_visits(clean, *walkers):
    """Count recursive value visits across all walks, including shared nodes."""
    code = {walker.__code__ for walker in walkers}
    previous = sys.getprofile()
    visits = 0

    def profile(frame, event, arg):
        nonlocal visits
        if event == "call" and frame.f_code in code:
            visits += 1

    try:
        sys.setprofile(profile)
        result = clean()
    finally:
        sys.setprofile(previous)
    return result, visits


def test_large_observation_preserves_bytes_with_fewer_visits(observation):
    redactor = rl.Redactor(ENVIRONMENT)
    expected, prior_visits = _count_visits(
        lambda: _two_pass_clean(redactor, observation), rl._json_value, _copy_redacted,
    )
    copy_walk = getattr(rl.Redactor, "_clean_value", None) or rl.Redactor._clean_validated
    result, visits = _count_visits(
        lambda: redactor.clean(observation), rl._json_value, copy_walk,
    )

    assert rl.canonical_bytes(result) == rl.canonical_bytes(expected)
    assert result["diagnostics"]["authorization"] == rl.REDACTED
    assert result["diagnostics"]["endpoint"] == rl.REDACTED
    assert b"fixture-private-value" not in rl.canonical_bytes(result)
    assert 0 < visits < prior_visits

    original = observation["snapshot"]
    cleaned = result["snapshot"]
    cleaned["entities"][0]["recipe"]["ingredients"][0]["iron-plate"] = 99
    assert original["entities"][0]["recipe"]["ingredients"] == [{"iron-plate": 2}]
    assert cleaned["entities"][1]["recipe"]["ingredients"] == [{"iron-plate": 2}]
    assert cleaned["history"][0] is not cleaned["history"][1]
    assert cleaned["history"][0] is not original["history"][0]


@pytest.mark.parametrize("invalid", [
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="infinity"),
    pytest.param({1: "numeric key"}, id="non-string-key"),
    pytest.param(("tuple",), id="unsupported-type"),
    pytest.param({"\ud800\udc00": "ambiguous key"}, id="ambiguous-unicode"),
])
def test_malformed_discarded_values_match_two_pass_errors(invalid):
    redactor = rl.Redactor(ENVIRONMENT)
    value = {"details": [{"authorization": {"nested": [invalid]}}]}
    with pytest.raises(ValueError) as baseline:
        _two_pass_clean(redactor, value)
    with pytest.raises(ValueError) as current:
        redactor.clean(value)
    assert str(current.value) == str(baseline.value)


def test_sealed_observation_matches_two_pass_artifacts(tmp_path, monkeypatch, observation):
    monkeypatch.setattr(rl.uuid, "uuid4", lambda: UUID("afcf9d12-5ecc-4964-850c-44357e27a37e"))

    def write_run(path):
        config = rl.RunConfiguration("mock", "hierarchical", "deterministic")
        with rl.ResearchLog(
            path, config, repo_dir=tmp_path, environ=ENVIRONMENT,
            monotonic_ns=count().__next__,
            utc_now=lambda: datetime(2026, 1, 1, tzinfo=timezone.utc),
        ) as writer:
            events_path = path / "events.jsonl"
            before = events_path.read_bytes()
            with pytest.raises(ValueError, match="finite JSON values and string keys"):
                writer.emit("observation", {"authorization": [{"hidden": object()}]})
            assert events_path.read_bytes() == before

            event = writer.emit("observation", observation)
            assert event["sequence"] == 2
            assert event["time"]["factorio_tick"] == observation["factorio_tick"]

    reference = tmp_path / "reference"
    current = tmp_path / "current"
    with monkeypatch.context() as patch:
        patch.setattr(rl.Redactor, "clean", _two_pass_clean)
        write_run(reference)
    write_run(current)

    # In both runs the rejected event samples the clock before refusing to write.
    for name in ("manifest.json", "events.jsonl", "integrity.json"):
        assert (current / name).read_bytes() == (reference / name).read_bytes()
    baseline = rl.verify_run(reference)
    verified = rl.verify_run(current, expected_final_hash=baseline["final_event_hash"])
    assert verified["complete"] is True
    assert verified["event_count"] == 3
