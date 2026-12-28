"""Unreadable archived paid selections must stop recovery before another call."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from jev_factorio import controller
from jev_factorio.blocked_recovery_archive import archive_full_tail, build_index
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.memory import CampaignMemory
from jev_factorio.skills import Plan, Step
from test_archived_abstention_resume import CountingClient
from test_blocked_persistence import LiveMockBackend, SOURCE
from test_blocked_recovery_archive import _allow_storage


@pytest.fixture
def archived_selection(tmp_path, monkeypatch):
    _allow_storage(monkeypatch)
    monkeypatch.setattr(controller, "gameplay_context", lambda: {"code_revision": SOURCE})
    backend = LiveMockBackend()
    client = CountingClient()
    checkpoint = tmp_path / "checkpoint.json"
    CampaignMemory(backend.session_id, "bootstrap_mining", active_goal="bootstrap_mining",
                   status="running", stalled_decisions=3).save(checkpoint)
    loop = HierarchicalLoop(backend, jev=client, policy="jev", target="bootstrap_mining",
                            checkpoint=str(checkpoint), resume_controller=True,
                            tick_seconds=0, persist_recoverable_blocks=True)
    if loop._safety is not None:
        loop._safety.admission = lambda *_args: None
    loop._work_candidates = lambda snapshot: ([Plan(
        "same-plan", "bootstrap_mining", "Same candidate",
        (Step("walk_to_iron", "near", "iron-ore"),))], "")
    assert loop.step()["model_call"] is True
    assert client.calls == 1
    attempts = loop.memory.blocked_recovery["attempts"]
    rejected = attempts[0].copy()
    assert rejected["outcome"] == "rejected" and "selection_batch" in rejected
    for i in range(1024 - len(attempts)):
        attempts.append({"source_revision": SOURCE.copy(),
                         "decision_input_sha256": hashlib.sha256(f"filler-{i}".encode()).hexdigest(),
                         "reason": "low choice confidence", "tick": 0, "outcome": "rejected"})
    loop.memory.blocked_recovery["last_input_sha256"] = attempts[-1]["decision_input_sha256"]
    index = archive_full_tail(checkpoint, loop.memory)
    index.close()
    loop.memory.save(checkpoint)
    digest = loop.memory.blocked_recovery_archive["head_sha256"]
    segment = checkpoint.with_name(checkpoint.name + ".blocked-recovery-archive") / f"segment-{digest}.json"
    return checkpoint, segment, rejected, backend.session_id


# Run the actual resume path in a separate process: an accidental blocking FIFO
# open must fail the test on timeout instead of hanging the test runner.
_RESUME = r'''
import sys
import json
from pathlib import Path
from jev_factorio import controller, operational_safety
from jev_factorio.controller import HierarchicalLoop
from test_archived_abstention_resume import CountingClient
from test_blocked_persistence import LiveMockBackend, SOURCE
operational_safety.storage_ready = lambda *args, **kwargs: True
controller.gameplay_context = lambda: {"code_revision": SOURCE}
checkpoint = Path(sys.argv[1])
before = checkpoint.read_bytes()
client = CountingClient()
backend = LiveMockBackend()
backend.session_id = json.loads(before)["session_id"]
loop = HierarchicalLoop(backend, jev=client, policy="jev", target="bootstrap_mining",
                        checkpoint=str(checkpoint), resume_controller=True,
                        tick_seconds=0, persist_recoverable_blocks=True)
if loop._safety is not None:
    loop._safety.admission = lambda *_args: None
try:
    loop.step()
except ValueError as error:
    assert "archive" in str(error).lower(), str(error)
else:
    raise AssertionError("unreadable history was accepted")
assert checkpoint.read_bytes() == before
assert client.calls == 0 and backend.actions == []
'''


def _assert_resume_refused(checkpoint):
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).parent), env.get("PYTHONPATH", "")])
    result = subprocess.run([sys.executable, "-c", _RESUME, str(checkpoint)],
                            capture_output=True, text=True, timeout=15, env=env)
    assert result.returncode == 0, result.stdout + result.stderr


def _assert_rejected_restored(checkpoint, rejected, session):
    restored = CampaignMemory.load(checkpoint, session, "bootstrap_mining")
    index = restored._blocked_recovery_archive_index
    try:
        assert index.find(SOURCE, rejected["decision_input_sha256"], memory=restored) == rejected
    finally:
        index.close()


@pytest.mark.skipif(not hasattr(os, "mkfifo") or not hasattr(os, "O_NONBLOCK"),
                    reason="named pipes and nonblocking open are unavailable")
def test_fifo_segment_refuses_restart_without_waiting(archived_selection):
    checkpoint, segment, rejected, session = archived_selection
    original = segment.read_bytes()
    before = checkpoint.read_bytes()
    segment.unlink()
    os.mkfifo(segment, 0o600)
    try:
        _assert_resume_refused(checkpoint)
        assert checkpoint.read_bytes() == before
    finally:
        segment.unlink()
        segment.write_bytes(original)
        segment.chmod(0o600)
    _assert_rejected_restored(checkpoint, rejected, session)


def test_digest_matched_deep_segment_refuses_restart(archived_selection):
    checkpoint, segment, rejected, session = archived_selection
    before = checkpoint.read_bytes()
    # A valid hash and pathname ensure the JSON decoder, rather than the digest
    # check, encounters the excessive nesting.
    raw = b'[' * 10000 + b'0' + b']' * 10000
    digest = hashlib.sha256(raw).hexdigest()
    replacement = segment.with_name(f"segment-{digest}.json")
    replacement.write_bytes(raw)
    replacement.chmod(0o600)
    data = json.loads(before)
    data["blocked_recovery_archive"]["head_sha256"] = digest
    checkpoint.write_text(json.dumps(data))
    tampered_checkpoint = checkpoint.read_bytes()
    try:
        memory = CampaignMemory.from_bytes(tampered_checkpoint, session, "bootstrap_mining")
        with pytest.raises(ValueError, match="archive segment.*malformed") as error:
            build_index(checkpoint, memory)
        assert isinstance(error.value.__cause__, RecursionError)
        _assert_resume_refused(checkpoint)
        assert checkpoint.read_bytes() == tampered_checkpoint
    finally:
        checkpoint.write_bytes(before)
        replacement.unlink()
    _assert_rejected_restored(checkpoint, rejected, session)


def test_canonical_comparison_recursion_is_archive_error(archived_selection, monkeypatch):
    from jev_factorio import blocked_recovery_archive as archive
    checkpoint, _segment, _rejected, session = archived_selection
    memory = CampaignMemory.from_bytes(checkpoint.read_bytes(), session, "bootstrap_mining")
    def too_deep(_value):
        raise RecursionError("excessive nesting")
    monkeypatch.setattr(archive, "_canonical", too_deep)
    with pytest.raises(ValueError, match="archive segment.*malformed"):
        build_index(checkpoint, memory)
