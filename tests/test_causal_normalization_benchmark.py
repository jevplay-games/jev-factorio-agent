"""Every timed causal normalization result must match the fixture."""
from dataclasses import asdict

import pytest

from benchmarks import benchmark_causal_payload_normalization as subject


def test_early_mismatch_is_not_hidden_by_later_samples(monkeypatch):
    original = subject.legacy_safe_payload
    calls = 0

    def transient(value, secrets):
        nonlocal calls
        calls += 1
        result = original(value, secrets)
        if calls == 5:
            result["snapshot"]["tick"] = -1
        return result

    monkeypatch.setattr(subject, "legacy_safe_payload", transient)
    with pytest.raises(AssertionError, match="^normalization arms changed the causal payload$"):
        subject.benchmark(20)


def test_json_type_change_is_detected(monkeypatch):
    original = subject.research_log._safe_observation_payload

    def changed(value, secrets):
        result = original(value, secrets)
        result["snapshot"]["tick"] = float(result["snapshot"]["tick"])
        return result

    monkeypatch.setattr(subject.research_log, "_safe_observation_payload", changed)
    with pytest.raises(AssertionError, match="^normalization arms changed the causal payload$"):
        subject.benchmark(20)


def test_matching_drift_in_both_arms_is_detected(monkeypatch):
    legacy = subject.legacy_safe_payload
    modern = subject.research_log._safe_observation_payload

    def drift(operation):
        def changed(value, secrets):
            result = operation(value, secrets)
            result["snapshot"]["tick"] = -1
            return result
        return changed

    monkeypatch.setattr(subject, "legacy_safe_payload", drift(legacy))
    monkeypatch.setattr(subject.research_log, "_safe_observation_payload", drift(modern))
    with pytest.raises(AssertionError, match="^normalization arms changed the causal payload$"):
        subject.benchmark(20)


def test_fixture_is_redacted_and_reports_matching_distributions():
    snapshot = subject.snapshot_fixture()
    result = subject.legacy_safe_payload({"snapshot": asdict(snapshot)}, ("fixture-token-1234",))
    encoded = subject.research_log.canonical_bytes(result)
    assert b"fixture-token-1234" not in encoded
    assert b"[REDACTED]" in encoded
    report = subject.benchmark(20)
    assert report["same_canonical_payload"] is True
    assert report["native_game_executed"] is False
    assert len({arm["payload_sha256"] for arm in report["arms"].values()}) == 1
    for arm in report["arms"].values():
        assert arm["wall_ns"]["count"] == arm["process_cpu_ns"]["count"] == 20
        assert arm["payload_bytes"] == len(encoded)
