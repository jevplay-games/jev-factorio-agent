"""The optional FLE display export must never replace controller outputs."""
import json
import os
from types import SimpleNamespace

import pytest

from jev_factorio import dashboard, main, research_catalog
from jev_factorio.backends.mock import MockBackend
from test_research_catalog import DATA_20, raw_catalog


@pytest.fixture
def cli_runner(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("JEV_DASHBOARD_EVENTS", "JEV_LOG_FILE", "JEV_RUN_DIR"):
        monkeypatch.delenv(name, raising=False)
    commands = []
    backend = MockBackend()
    backend._instance = SimpleNamespace(rcon_client=SimpleNamespace(
        send_command=lambda command: commands.append(command) or json.dumps(raw_catalog(DATA_20))))
    monkeypatch.setattr(main, "make_backend", lambda *args, **kwargs: backend)

    def run(checkpoint, log, events=None):
        argv = ["jev-factorio", "--controller", "hierarchical", "--backend", "fle",
                "--policy", "deterministic", "--target", "bootstrap_mining", "--steps", "1",
                "--tick-seconds", "0.001", "--checkpoint", str(checkpoint), "--log-file", str(log)]
        if events is not None:
            argv += ["--dashboard-events", str(events)]
        monkeypatch.setattr("sys.argv", argv)
        main.cli()
    return run, commands


@pytest.mark.parametrize("selected,alias", [
    ("events", "direct"), ("log", "direct"), ("checkpoint", "direct"),
    ("checkpoint", "parent-symlink"), ("checkpoint", "casefold"),
    ("log", "hardlink"), ("events", "hardlink"),
])
def test_conflicts_skip_export_and_preserve_controller_outputs(tmp_path, cli_runner, capsys, selected, alias):
    run, commands = cli_runner
    event_dir, log_dir, checkpoint_dir = (tmp_path / name for name in ("events", "logs", "checkpoints"))
    for directory in (event_dir, log_dir, checkpoint_dir):
        directory.mkdir()
    sidecar = event_dir / research_catalog.FILENAME
    events, log, checkpoint = event_dir / "events.jsonl", log_dir / "game.jsonl", checkpoint_dir / "save.json"
    if selected == "events":
        events = sidecar if alias == "direct" else event_dir / "events.jsonl"
    elif selected == "log":
        log = sidecar if alias == "direct" else log_dir / "game.jsonl"
    else:
        checkpoint = sidecar
        if alias == "parent-symlink":
            link = tmp_path / "alias"
            link.symlink_to(event_dir, target_is_directory=True)
            checkpoint = link / research_catalog.FILENAME
        elif alias == "casefold":
            checkpoint = event_dir / research_catalog.FILENAME.upper()
    if alias == "hardlink":
        sidecar.write_bytes(b"")
        os.link(sidecar, log if selected == "log" else events)
    run(checkpoint, log, events)
    err = capsys.readouterr().err
    assert not commands
    assert "Research catalog not exported" in err
    assert len(err) < 300
    assert json.loads(checkpoint.read_text())["session_id"]
    assert [json.loads(line) for line in log.read_text().splitlines()]
    assert [json.loads(line) for line in events.read_text().splitlines()]
    if alias == "hardlink":
        assert os.path.samefile(sidecar, log if selected == "log" else events)


@pytest.mark.parametrize("log_only", [False, True])
def test_distinct_paths_export_and_viewer_discovers_catalog(tmp_path, cli_runner, monkeypatch, log_only):
    run, commands = cli_runner
    event_dir, log_dir, checkpoint_dir = (tmp_path / name for name in ("events", "logs", "checkpoints"))
    for directory in (event_dir, log_dir, checkpoint_dir):
        directory.mkdir()
    events, log, checkpoint = event_dir / "events.jsonl", log_dir / "game.jsonl", checkpoint_dir / "save.json"
    run(checkpoint, log, None if log_only else events)
    assert len(commands) == 1
    source = log if log_only else events
    sidecar = source.with_name(research_catalog.FILENAME)
    assert research_catalog.read(sidecar)["version"] == "2.0.77"
    assert json.loads(checkpoint.read_text())["session_id"]
    assert [json.loads(line) for line in log.read_text().splitlines()]
    if not log_only:
        assert [json.loads(line) for line in events.read_text().splitlines()]
        assert not (log_dir / research_catalog.FILENAME).exists()

    seen = []
    class Server:
        server_port = 8765
        def __init__(self, port, monitor, icon_dir):
            seen.append(monitor)
        def serve_forever(self):
            seen[0].poll()
        def server_close(self):
            pass
    class Thread:
        def __init__(self, **kwargs):
            pass
        def start(self):
            pass
        def join(self, timeout):
            pass
    monkeypatch.setattr(dashboard, "DashboardServer", Server)
    monkeypatch.setattr(dashboard.threading, "Thread", Thread)
    monkeypatch.setattr("sys.argv", ["dashboard", "--log-file" if log_only else "--events", str(source)])
    dashboard.cli()
    assert seen[0].research_path == sidecar
    assert seen[0].research_tree is not None


def test_log_only_conflict_skips_export(tmp_path, cli_runner, capsys):
    run, commands = cli_runner
    log = tmp_path / research_catalog.FILENAME
    checkpoint = tmp_path / "checkpoint.json"
    run(checkpoint, log)
    assert not commands
    assert "Research catalog not exported" in capsys.readouterr().err
    assert json.loads(checkpoint.read_text())["session_id"]
    assert [json.loads(line) for line in log.read_text().splitlines()]


def test_uncheckable_sidecar_skips_export(tmp_path, cli_runner, monkeypatch, capsys):
    run, commands = cli_runner
    log = tmp_path / "game.jsonl"
    checkpoint = tmp_path / "checkpoint.json"
    sidecar = tmp_path / research_catalog.FILENAME
    original_resolve = type(sidecar).resolve

    def resolve(path, *args, **kwargs):
        if path == sidecar:
            raise OSError("unavailable")
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(type(sidecar), "resolve", resolve)
    run(checkpoint, log)
    assert not commands
    assert "Research catalog not exported" in capsys.readouterr().err
    assert not sidecar.exists()
    assert json.loads(checkpoint.read_text())["session_id"]
    assert [json.loads(line) for line in log.read_text().splitlines()]
