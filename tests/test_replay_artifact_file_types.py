"""Replay accepts bounded regular artifacts and rejects unusable entries."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from jev_factorio.replay import ReplayInputError, replay_log
from jev_factorio.research_log import ResearchLog, RunConfiguration, verify_run


@pytest.fixture
def run(tmp_path):
    path = tmp_path / "run"
    with ResearchLog(path, RunConfiguration("mock", "flat", "jev"), environ={}):
        pass
    return path


@pytest.mark.skipif(not hasattr(os, "mkfifo") or not hasattr(os, "O_NONBLOCK"),
                    reason="nonblocking FIFO opens are unavailable")
@pytest.mark.parametrize("name", ["events.jsonl", "integrity.json", "manifest.json"])
def test_fifo_is_rejected_without_blocking(run, name):
    target = run / name
    target.unlink()
    os.mkfifo(target)
    code = ("from jev_factorio.replay import replay_log, ReplayInputError\n"
            "import sys\n"
            "try: replay_log(sys.argv[1])\n"
            "except ReplayInputError: sys.exit(0)\n"
            "sys.exit(1)\n")
    result = subprocess.run([sys.executable, "-c", code, str(run)],
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    assert target.is_fifo()


@pytest.mark.parametrize("name", ["integrity.json", "manifest.json"])
def test_directory_and_dangling_link_metadata_are_errors(run, name):
    target = run / name
    target.unlink()
    target.mkdir()
    with pytest.raises(ReplayInputError):
        replay_log(run)
    target.rmdir()
    try:
        target.symlink_to("missing-target")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    with pytest.raises(ReplayInputError):
        replay_log(run)


@pytest.mark.parametrize("name", ["events.jsonl", "integrity.json", "manifest.json"])
def test_open_failure_is_sanitized_and_does_not_modify_inputs(run, name, monkeypatch):
    import jev_factorio.replay as replay

    before = {p.name: p.read_bytes() for p in run.iterdir()}
    real_open = os.open

    def denied(path, flags, *args, **kwargs):
        if Path(path).name == name:
            raise PermissionError("private contents and path")
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(replay.os, "open", denied)
    with pytest.raises(ReplayInputError) as exc:
        replay_log(run)
    assert "private contents" not in str(exc.value)
    assert before == {p.name: p.read_bytes() for p in run.iterdir()}


def test_canonical_writer_missing_seal_and_standalone(run):
    expected = verify_run(run)
    report = replay_log(run, format="research-v1")
    assert report.integrity["status"] == "verified_source"
    assert report.integrity["final_event_hash"] == expected["final_event_hash"]
    (run / "integrity.json").unlink()
    report = replay_log(run, format="research-v1")
    assert report.status == "incomplete"
    assert report.integrity["status"] == "incomplete_source"
    assert any(f.code == "missing_integrity_seal" for f in report.findings)
    (run / "integrity.json").mkdir()
    (run / "manifest.json").unlink()
    (run / "manifest.json").mkdir()
    report = replay_log(run / "events.jsonl", format="research-v1")
    assert report.manifest is None
    assert report.integrity["status"] == "incomplete_source"
