"""Paid abstentions remain deduplicated after their attempt tail is archived."""
from copy import deepcopy
import hashlib

from jev_factorio import blocked_persistence, controller
from jev_factorio.blocked_recovery_archive import archive_full_tail
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.jev_client import MockJevClient
from jev_factorio.memory import CampaignMemory
from jev_factorio.skills import Plan, Step
from test_blocked_persistence import LiveMockBackend, SOURCE
from test_blocked_recovery_archive import _allow_storage


class CountingClient(MockJevClient):
    is_mock = False
    uses_http_provider = False
    model = "offline-abstention"

    def __init__(self):
        self.calls = 0
        self.abstain = True

    def evaluate(self, state, questions):
        self.calls += 1
        answers = super().evaluate(state, questions)
        if self.abstain:
            choice = answers["candidate"]
            choice["choice"] = "observe"
            choice["probabilities"] = {name: float(name == "observe")
                                       for name in choice["probabilities"]}
        return answers


def test_archived_abstention_waits_across_restarts_and_changed_frontier_selects(
        tmp_path, monkeypatch):
    monkeypatch.setattr(controller, "gameplay_context", lambda: {"code_revision": SOURCE})
    _allow_storage(monkeypatch)
    backend = LiveMockBackend()
    client = CountingClient()
    checkpoint = tmp_path / "checkpoint.json"
    memory = CampaignMemory(
        backend.session_id, "bootstrap_mining", active_goal="bootstrap_mining",
        status="running", stalled_decisions=3, failures={"old-plan": 2},
        history=[{"kind": "preserved", "marker": "history"}])
    memory.save(checkpoint)
    current = {"id": "same-plan"}

    def resume():
        loop = HierarchicalLoop(
            backend, jev=client, policy="jev", target="bootstrap_mining",
            checkpoint=str(checkpoint), resume_controller=True, tick_seconds=0,
            persist_recoverable_blocks=True)
        if loop._safety is not None:
            loop._safety.admission = lambda *_args: None
        loop._work_candidates = lambda snapshot: ([Plan(
            current["id"], "bootstrap_mining", "Same candidate",
            (Step("walk_to_iron", "near", "iron-ore"),))], "")
        return loop

    loop = resume()
    first = loop.step()
    assert first["model_call"] is True
    assert client.calls == 1 and backend.actions == []
    assert loop.memory.status == "blocked" and loop.memory.reason == "model abstention"
    abstention = deepcopy(loop.memory.blocked_recovery["attempts"][-1])
    assert abstention["outcome"] == "rejected" and abstention["reason"] == "model abstention"
    assert "selection_batch" in abstention
    history = deepcopy(loop.memory.history)
    failures = deepcopy(loop.memory.failures)

    # Fill the remaining tail with distinct historical rows; the abstention is
    # produced above by the real selector and retains its complete batch data.
    attempts = loop.memory.blocked_recovery["attempts"]
    for i in range(1024 - len(attempts)):
        attempts.append({"source_revision": SOURCE.copy(),
                         "decision_input_sha256": hashlib.sha256(f"filler-{i}".encode()).hexdigest(),
                         "reason": "low choice confidence", "tick": 0,
                         "outcome": "rejected"})
    loop.memory.blocked_recovery["last_input_sha256"] = attempts[-1]["decision_input_sha256"]
    loop.memory.save(checkpoint)
    index = archive_full_tail(checkpoint, loop.memory)
    pointer = deepcopy(loop.memory.blocked_recovery_archive)
    assert pointer["entry_count"] == 1024 and pointer["segment_count"] == 1
    assert loop.memory.blocked_recovery["attempts"] == []
    blocked_persistence.record_attempt(
        loop.memory, SOURCE, hashlib.sha256(b"active-tail").hexdigest(),
        "low choice confidence", 0, archive_index=index)
    blocked_persistence.finish_attempt(
        loop.memory, SOURCE, hashlib.sha256(b"active-tail").hexdigest(), "rejected", archive_index=index)
    active_tail = deepcopy(loop.memory.blocked_recovery["attempts"])
    loop.memory.save(checkpoint)
    index.close()

    for restart in range(2):
        backend.tick += 100
        loop = resume()
        for _ in range(4):
            backend.tick += 1
            waiting = loop.step()
            assert waiting["model_call"] is False
            assert waiting["persistent_recovery"]["phase"] == "alternatives_exhausted_waiting"
            assert 0 < loop.persistent_recovery_wait_seconds() <= 300
        assert client.calls == 1 and backend.actions == []
        assert not loop.terminal and loop.memory.pending is None
        assert loop.memory.blocked_recovery["attempts"] == active_tail
        assert loop.memory.blocked_recovery_archive == pointer
        assert loop.memory._blocked_recovery_archive_index.find(
            SOURCE, abstention["decision_input_sha256"], memory=loop.memory) == abstention
        assert loop.memory.failures == failures
        assert loop.memory.history[:len(history)] == history

    # New inventory changes the state; the normal mock answers must still pass
    # the selector's independent choice and candidate gates.
    backend.inv["iron-ore"] = 1
    current["id"] = "changed-plan"
    client.abstain = False
    changed = loop.step()
    assert changed["model_call"] is True and client.calls == 2
    assert loop.memory.blocked_recovery["attempts"][-1]["outcome"] == "selected"
    assert loop.memory.blocked_recovery_archive == pointer
    assert loop.memory.failures == failures
    assert loop.memory.history[:len(history)] == history
