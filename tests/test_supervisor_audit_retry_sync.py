"""Audit barriers and outbox recovery using local files only."""
import json
import os
import stat

import pytest

from jev_factorio.provenance import append_audit
from jev_factorio.supervisor import Supervisor, SupervisorConfig


@pytest.fixture
def supervisor(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    config = SupervisorConfig(state_dir=state_dir, checkpoint=tmp_path / "checkpoint",
                              session_id="session", started_at=1,
                              repair_command=["repair"], cwd=tmp_path)
    instance = Supervisor(config, popen=lambda *a, **k: pytest.fail("child launched"))
    instance.state = {"run_id": "run", "audit_pending": {
        "run_id": "run", "event_id": "one", "sequence": 1,
    }}
    instance.save()
    return instance


@pytest.mark.parametrize("replay", [False, True], ids=["initial", "replay"])
@pytest.mark.parametrize("failure", ["file", "directory"])
def test_flush_barriers_failure_and_recovery(supervisor, monkeypatch, replay, failure):
    path = supervisor.config.state_dir / "events.jsonl"
    pending = supervisor.state["audit_pending"].copy()
    if replay:
        append_audit(path, pending)

    real_fsync = os.fsync
    calls = []
    descriptors = []

    def sync(fd):
        kind = "directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file"
        calls.append(kind)
        descriptors.append(fd)
        if kind == failure:
            raise OSError("injected sync failure")
        real_fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", sync)
        with pytest.raises(OSError, match="injected sync failure"):
            supervisor._flush_audit()
        assert calls == (["file"] if failure == "file" else ["file", "directory"])
        for fd in descriptors:
            with pytest.raises(OSError):
                os.fstat(fd)
    assert supervisor.state["audit_pending"] == pending
    assert json.loads(supervisor.state_path.read_text())["audit_pending"] == pending
    assert [json.loads(line) for line in path.read_text().splitlines()] == [pending]

    calls.clear()
    def successful_sync(fd):
        calls.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        real_fsync(fd)

    # Track only audit barriers: clearing the outbox also syncs its state file.
    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", successful_sync)
        supervisor._flush_audit()
    assert calls[:2] == ["file", "directory"]
    assert supervisor.state["audit_pending"] is None
    assert json.loads(supervisor.state_path.read_text())["audit_pending"] is None
    assert [json.loads(line) for line in path.read_text().splitlines()] == [pending]


@pytest.mark.parametrize("tail,record,error", [
    (b'{"event_id":"one","run_id":"run","sequence":1}\n',
     {"event_id": "one", "run_id": "run", "sequence": 1, "changed": True}, "collision"),
    (b'{"event_id":"one"',
     {"event_id": "one", "run_id": "run", "sequence": 1}, "incomplete tail"),
])
def test_rejected_tail_has_no_write_or_sync(tmp_path, monkeypatch, tail, record, error):
    path = tmp_path / "events.jsonl"
    path.write_bytes(tail)
    monkeypatch.setattr(os, "fsync", lambda fd: pytest.fail("rejected tail synchronized"))
    with pytest.raises(ValueError, match=error):
        append_audit(path, record)
    assert path.read_bytes() == tail
