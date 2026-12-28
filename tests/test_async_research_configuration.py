"""Async research settings are explicit, bounded, and backward compatible."""
import json
import sys
from dataclasses import asdict, replace

import pytest

from jev_factorio import main
from jev_factorio import research_log as rl


@pytest.fixture(autouse=True)
def offline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("TYPESAFE_API_KEY", "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID",
                "JEV_RUN_DIR", "JEV_LOG_FILE", "JEV_DASHBOARD_EVENTS", "JEV_BACKEND"):
        monkeypatch.delenv(key, raising=False)


def invoke(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["jev-factorio", *map(str, args)])
    main.cli()


@pytest.mark.parametrize("timeout,expected", [(None, 30.0), ("2.5", 2.5)])
def test_async_cli_manifest_matches_initialization(tmp_path, monkeypatch, timeout, expected):
    monkeypatch.setenv("TYPESAFE_API_KEY", "secret-test-credential")
    monkeypatch.setenv("TYPESAFE_BASE_URL", "https://private.example.invalid")
    run = tmp_path / "run"
    args = ["--backend", "mock", "--controller", "hierarchical", "--mock-model",
            "--async-decisions", "--checkpoint", tmp_path / "checkpoint", "--steps", "1",
            "--tick-seconds", "0", "--run-dir", run]
    if timeout is not None:
        args += ["--async-decision-timeout-seconds", timeout]
    invoke(monkeypatch, *args)
    manifest = json.loads((run / "manifest.json").read_bytes())
    config = manifest["configuration"]
    events = [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines()]
    initialized = next(e for e in events if e["event_type"] == "controller_initialized")
    status = initialized["payload"]["async_decisions"]
    assert config["async_decisions"] is True
    assert config["async_decision_timeout_seconds"] == status["decision_deadline_seconds"] == expected
    assert status["provider"] == "mock" and status["transport_timeout_seconds"] is None
    assert rl.verify_run(run)["complete"] is True
    serialized = json.dumps(manifest)
    assert str(tmp_path) not in serialized
    assert "secret-test-credential" not in serialized
    assert "private.example.invalid" not in serialized


def test_sync_cli_records_no_deadline(tmp_path, monkeypatch):
    run = tmp_path / "run"
    invoke(monkeypatch, "--backend", "mock", "--steps", "1", "--tick-seconds", "0", "--run-dir", run)
    config = json.loads((run / "manifest.json").read_bytes())["configuration"]
    assert config["async_decisions"] is False
    assert config["async_decision_timeout_seconds"] is None
    assert rl.verify_run(run)["complete"] is True


def test_historical_sealed_manifest_remains_readable(tmp_path, monkeypatch):
    original = rl.asdict
    def historical(value):
        result = original(value)
        result.pop("async_decisions", None)
        result.pop("async_decision_timeout_seconds", None)
        return result
    monkeypatch.setattr(rl, "asdict", historical)
    run = tmp_path / "old"
    writer = rl.ResearchLog(run, rl.RunConfiguration(backend="mock", controller="flat", policy="jev"))
    writer.finish("returned")
    before = (run / "manifest.json").read_bytes()
    assert rl.verify_run(run)["complete"] is True
    assert (run / "manifest.json").read_bytes() == before
    config = rl.RunConfiguration(**json.loads(before)["configuration"])
    assert config.async_decision_timeout_seconds is None


@pytest.mark.parametrize("changes", [
    {"async_decisions": 1}, {"async_decision_timeout_seconds": 1},
    {"async_decisions": True, "async_decision_timeout_seconds": None},
    *({"async_decisions": True, "async_decision_timeout_seconds": v} for v in [True, "1", 0, -1, 30.1, 10**400, float('nan'), float('inf')]),
    {"async_decisions": True, "async_decision_timeout_seconds": 1, "controller": "flat"},
    {"async_decisions": True, "async_decision_timeout_seconds": 1, "checkpoint_enabled": False},
    {"async_decisions": True, "async_decision_timeout_seconds": 1, "policy": "deterministic"},
    {"async_decisions": True, "async_decision_timeout_seconds": 1, "reconcile_only": True},
    {"async_decisions": True, "async_decision_timeout_seconds": 1, "two_stage_decisions": True},
])
def test_invalid_configuration_rejected(changes):
    config = rl.RunConfiguration(backend="mock", controller="hierarchical", policy="jev", checkpoint_enabled=True)
    with pytest.raises(ValueError):
        rl._configuration(asdict(replace(config, **changes)))


@pytest.mark.parametrize("missing", ["async_decisions", "async_decision_timeout_seconds"])
def test_partial_new_fields_are_rejected(missing):
    config = asdict(rl.RunConfiguration(backend="mock", controller="flat", policy="jev"))
    del config[missing]
    with pytest.raises(ValueError):
        rl._configuration(config)


@pytest.mark.parametrize("deadline", [0.001, 30])
@pytest.mark.parametrize("policy", ["jev", "hybrid"])
def test_valid_async_configuration_boundaries(deadline, policy):
    config = rl.RunConfiguration(backend="mock", controller="hierarchical", policy=policy,
                                 checkpoint_enabled=True, async_decisions=True,
                                 async_decision_timeout_seconds=deadline)
    rl._configuration(asdict(config))


@pytest.mark.parametrize("extra", [
    ["--async-decision-timeout-seconds", "1"],
    ["--async-decisions", "--controller", "flat", "--mock-model"],
    ["--async-decisions", "--controller", "hierarchical", "--mock-model"],
    ["--async-decisions", "--controller", "hierarchical", "--mock-model",
     "--checkpoint", "controller.json", "--two-stage-decisions"],
    ["--async-decisions", "--controller", "hierarchical", "--mock-model",
     "--checkpoint", "controller.json", "--async-decision-timeout-seconds", "nan"],
])
def test_cli_rejection_creates_no_outputs(tmp_path, monkeypatch, extra):
    with pytest.raises(SystemExit):
        invoke(monkeypatch, "--backend", "mock", "--run-dir", tmp_path / "run", *extra)
    assert not (tmp_path / "run").exists()
    assert not (tmp_path / "controller.json").exists()
