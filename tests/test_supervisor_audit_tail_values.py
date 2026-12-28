"""Outbox retries compare unambiguous serialized audit values."""
import json
import os
import stat

import pytest

from jev_factorio.supervisor import Supervisor, SupervisorConfig


@pytest.fixture
def supervisor(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    instance = Supervisor(SupervisorConfig(
        state_dir=state_dir, checkpoint=tmp_path / "checkpoint",
        session_id="session", started_at=1, repair_command=["repair"], cwd=tmp_path,
    ), popen=lambda *a, **k: pytest.fail("child launched"))
    instance.state = {"run_id": "run", "audit_pending": {
        "run_id": "run", "event_id": "one", "sequence": 1,
        "payload": {"values": [1, {"flag": True, "count": 1}]},
    }}
    instance.save()
    return instance


@pytest.mark.parametrize("tail", [
    b'{"run_id":"run","event_id":"one","sequence":1,"payload":{"values":[true,{"flag":true,"count":1}]}}\n',
    b'{"run_id":"run","event_id":"one","sequence":1,"payload":{"values":[1,{"flag":1,"count":1}]}}\n',
    b'{"run_id":"run","event_id":"one","sequence":1,"payload":{"values":[1,{"flag":true,"count":1.0}]}}\n',
    b'{"run_id":"run","event_id":"other","event_id":"one","sequence":1,"payload":{"values":[1,{"flag":true,"count":1}]}}\n',
    b'{"run_id":"run","event_id":"one","sequence":1,"payload":{"values":[1,{"flag":false,"flag":true,"count":1}]}}\n',
    b'{"run_id":"run","event_id":"other","sequence":true}\n',
    b'{"run_id":"run","event_id":"other","sequence":1,"x":NaN}\n',
    b'{"run_id":"run","event_id":"other","sequence":1,"x":Infinity}\n',
    b'{"run_id":"run","event_id":"other","sequence":1,"x":1e999}\n',
])
def test_rejected_tail_preserves_outbox_and_bytes(supervisor, monkeypatch, tail):
    pending = supervisor.state["audit_pending"]
    # A predecessor sequence of true otherwise compares equal to 1.
    if b'"event_id":"other","sequence":' in tail:
        pending["sequence"] = 2
        supervisor.save()
    path = supervisor.config.state_dir / "events.jsonl"
    path.write_bytes(b'{"older":"untouched"}\n' + tail)
    before = path.read_bytes()
    state_before = supervisor.state_path.read_bytes()
    monkeypatch.setattr(os, "fsync", lambda fd: pytest.fail("rejected tail synchronized"))
    with pytest.raises(ValueError):
        supervisor._flush_audit()
    assert path.read_bytes() == before
    assert supervisor.state_path.read_bytes() == state_before
    assert supervisor.state["audit_pending"] == pending


def test_multiblock_retry_then_next_event(supervisor, monkeypatch):
    pending = supervisor.state["audit_pending"]
    pending["padding"] = "x" * 10000
    supervisor.save()
    path = supervisor.config.state_dir / "events.jsonl"
    tail = (json.dumps(pending, sort_keys=False, indent=None, separators=(", ", ": ")) + "\n").encode()
    before = b'{"old":true}\n' + tail
    path.write_bytes(before)
    real_fsync = os.fsync
    calls = []

    def sync(fd):
        calls.append("directory" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", sync)
    supervisor._flush_audit()
    assert calls[:2] == ["file", "directory"]
    assert path.read_bytes() == before
    assert supervisor.state["audit_pending"] is None
    next_event = {"run_id": "run", "event_id": "two", "sequence": 2}
    supervisor.save(audit_pending=next_event)
    calls.clear()
    supervisor._flush_audit()
    assert calls[:2] == ["file", "directory"]
    assert path.read_bytes().startswith(before)
    assert json.loads(path.read_bytes()[len(before):]) == next_event
    assert supervisor.state["audit_pending"] is None
