"""Exercise gameplay wait compression alongside the independent research chain."""
import json
from copy import deepcopy
from dataclasses import replace

from jev_factorio import blocked_persistence, controller
from jev_factorio.acceptance_io import records
from jev_factorio.backends.mock import MockBackend
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.jev_client import MockJevClient
from jev_factorio.memory import CampaignMemory
from jev_factorio.research_log import ResearchLog, RunConfiguration, verify_run
from jev_factorio.skills import Plan, Step
from jev_factorio.wait_record_codec import MARKER


SOURCE = {"commit": "2" * 40, "source_sha256": "c" * 64}


class SyntheticBackend(MockBackend):
    def __init__(self):
        super().__init__()
        self.actions = []
        # Repeated evidence is large enough to make a delta worthwhile.
        self.inv.update({f"fixture-item-{i:03d}": i + 1 for i in range(200)})

    def observe(self):
        return replace(super().observe(), world_kind="fle")

    def act(self, action):
        self.actions.append(action)
        return super().act(action)


class RejectingClient(MockJevClient):
    is_mock = False
    uses_http_provider = False

    def __init__(self):
        self.requests = []

    def evaluate(self, state, questions):
        self.requests.append(deepcopy({"state": state, "questions": questions}))
        answers = super().evaluate(state, questions)
        answers["candidate"]["confidence"] = 0.1
        return answers


def test_persistent_wait_deltas_leave_research_chain_intact(tmp_path, monkeypatch):
    monkeypatch.setattr(controller, "gameplay_context", lambda: {"code_revision": SOURCE})
    backend, client = SyntheticBackend(), RejectingClient()
    checkpoint = tmp_path / "checkpoint.json"
    gameplay = tmp_path / "gameplay.jsonl"
    research = tmp_path / "research"
    memory = CampaignMemory(backend.session_id, "bootstrap_mining",
                            active_goal="bootstrap_mining", last_tick=0,
                            status="blocked", reason="low choice confidence",
                            stalled_decisions=5)
    blocked_persistence.record_attempt(memory, SOURCE, "f" * 64, memory.reason, 0)
    memory.save(checkpoint)

    with ResearchLog(research, RunConfiguration("mock", "hierarchical", "jev"),
                     environ={}) as sink:
        loop = HierarchicalLoop(
            backend, jev=client, policy="jev", target="bootstrap_mining",
            checkpoint=str(checkpoint), resume_controller=True, tick_seconds=0,
            persist_recoverable_blocks=True, log_file=str(gameplay), research_log=sink)
        if loop._safety is not None:
            loop._safety.admission = lambda *_args: None
        loop._work_candidates = lambda snapshot: ([Plan(
            "lab-insert", "bootstrap_mining", "Insert a paid lab item",
            (Step("factory_insert", "transfer", parameters={
                "role": "utility:lab", "item": "iron-plate", "quantity": 1,
                "receipt": f"{snapshot.tick}:factory_insert:utility:lab:iron-plate",
            }),))], "")

        returned = [deepcopy(loop.step())]
        request_counts = [len(client.requests)]
        for tick in (100, 200, 300, 400):
            backend.tick = tick
            returned.append(deepcopy(loop.step()))
            request_counts.append(len(client.requests))
        backend.tick = 401
        backend.inv["iron-ore"] = 1
        returned.append(deepcopy(loop.step()))
        request_counts.append(len(client.requests))

    assert request_counts == [1, 1, 1, 1, 1, 2]
    assert backend.actions == []
    assert [row["model_call"] for row in returned] == [True, False, False, False, False, True]
    assert all(row["persistent_recovery"]["phase"] == "alternatives_exhausted_waiting"
               for row in returned[1:-1])
    raw = gameplay.read_bytes()
    physical = [json.loads(line) for line in raw.splitlines()]
    assert len(physical) == len(returned)
    assert MARKER not in physical[0] and physical[0]["model_call"] is True
    assert any(MARKER in row for row in physical[1:-1])
    assert MARKER not in physical[-1] and physical[-1]["model_call"] is True
    decoded = records(raw)
    for key in ("tick", "outcome", "model_call"):
        assert [row[key] for row in decoded] == [row[key] for row in returned]

    verified = verify_run(research)
    assert verified["complete"] is True and verified["outcome"] == "returned"
    events = [json.loads(line) for line in (research / "events.jsonl").read_text().splitlines()]
    assert verified["event_count"] == len(events)
    requests = [event["payload"] for event in events if event["event_type"] == "model_request"]
    assert len(requests) == len(client.requests) == 2
    for payload, request in zip(requests, client.requests):
        assert payload["state"] == json.loads(json.dumps(request["state"]))
        assert payload["questions"] == json.loads(json.dumps(request["questions"]))
    observations = [event for event in events if event["event_type"] == "observation"]
    assert [event["time"]["factorio_tick"] for event in observations] == [0, 100, 200, 300, 400, 401]
    snapshots = [event["payload"]["snapshot"] for event in observations]
    assert [snapshot["tick"] for snapshot in snapshots] == [0, 100, 200, 300, 400, 401]
    assert all(snapshot["inventory"].get("iron-ore", 0) == 0 for snapshot in snapshots[:-1])
    assert snapshots[-1]["inventory"]["iron-ore"] == 1
    decisions = [event for event in events if event["event_type"] == "decision"]
    assert [event["time"]["factorio_tick"] for event in decisions] == [0, 401]
    assert all(event["payload"]["diagnostics"]["outcome"] == "low_choice_confidence"
               and event["payload"]["model_called"] is True for event in decisions)
    assert all(MARKER not in json.dumps(event["payload"]) for event in events)
