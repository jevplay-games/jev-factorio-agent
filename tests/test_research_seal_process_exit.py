"""Linux process exits at research sealing boundaries, not power-loss tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from jev_factorio import research_log as log


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires Linux fsync behavior")


_CHILD = r'''
import os
import sys
from pathlib import Path
from jev_factorio import research_log as log

run_dir = Path(sys.argv[1])
point = sys.argv[2]
outcome = sys.argv[3]
original_document = log._write_document

def interrupt_seal(path, value):
    if path.name != "integrity.json":
        return original_document(path, value)
    # finish() calls this only after the terminal append and its fsync return.
    if point == "before_seal":
        os._exit(71)
    if point == "torn_seal":
        def partial_write(stream, data):
            stream.write(data[:len(data) // 2])
            stream.flush()
            os._exit(72)
        log._write_durable = partial_write
    return original_document(path, value)

log._write_document = interrupt_seal
writer = log.ResearchLog(
    run_dir, log.RunConfiguration("mock", "hierarchical", "deterministic"),
    repo_dir=Path.cwd(), environ={}, monotonic_ns=lambda: 1,
)
writer.emit("observation", {"value": 1})
writer.finish(outcome, error_type="ExampleError" if outcome == "error" else None)
if point == "published":
    os._exit(73)
os._exit(74)  # An intended interruption was missed.
'''


@pytest.mark.parametrize(("point", "exit_code"), [
    ("before_seal", 71), ("torn_seal", 72), ("published", 73),
])
@pytest.mark.parametrize("outcome", ["returned", "error", "interrupted"])
def test_process_exit_during_sealing_preserves_evidence(tmp_path, point, exit_code, outcome):
    repo_root = Path(__file__).resolve().parents[1]
    run_dir = tmp_path / "run"
    env = {key: os.environ[key] for key in ("PATH", "PYTHONPATH") if key in os.environ}
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(repo_root / "src"), env.get("PYTHONPATH", "")) if part
    )
    child = subprocess.run(
        [sys.executable, "-c", _CHILD, str(run_dir), point, outcome],
        cwd=repo_root, env=env, capture_output=True, text=True, timeout=30,
    )
    assert child.returncode == exit_code, child.stderr

    artifacts = {path.name: path.read_bytes() for path in run_dir.iterdir()}
    records = [json.loads(line) for line in artifacts["events.jsonl"].splitlines()]
    assert [event["event_type"] for event in records] == [
        "run_started", "observation", "run_finished",
    ]
    assert records[-1]["payload"] == {
        "outcome": outcome, "error_type": "ExampleError" if outcome == "error" else None,
    }

    if point == "before_seal":
        assert "integrity.json" not in artifacts
        with pytest.raises(ValueError, match="incomplete or unsealed"):
            log.verify_run(run_dir)
        result = log.verify_run(run_dir, allow_incomplete=True)
        assert result["complete"] is False
    elif point == "torn_seal":
        assert artifacts["integrity.json"] and not artifacts["integrity.json"].endswith(b"\n")
        for allow_incomplete in (False, True):
            with pytest.raises(ValueError):
                log.verify_run(run_dir, allow_incomplete=allow_incomplete)
    else:
        result = log.verify_run(run_dir)
        assert result["complete"] is True
        assert log.verify_run(run_dir, allow_incomplete=True) == result
        seal = json.loads(artifacts["integrity.json"])
        assert seal["event_count"] == len(records)
        assert seal["final_event_hash"] == records[-1]["event_hash"]
        assert seal["run_id"] == result["run_id"]
        assert seal["manifest_hash"] == result["manifest_hash"]

    if point != "torn_seal":
        assert result["outcome"] == outcome
        assert result["event_count"] == len(records) == 3
        assert result["final_event_hash"] == records[-1]["event_hash"]

    with pytest.raises(FileExistsError):
        log.ResearchLog(
            run_dir, log.RunConfiguration("mock", "hierarchical", "deterministic"),
            repo_dir=tmp_path, environ={}, monotonic_ns=lambda: 1,
        )
    assert {path.name: path.read_bytes() for path in run_dir.iterdir()} == artifacts
