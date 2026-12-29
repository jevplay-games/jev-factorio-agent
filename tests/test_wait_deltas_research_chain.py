"""Exercise gameplay and dashboard wait compression alongside the independent research chain."""
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio import blocked_persistence, controller, dashboard, judgments
from jev_factorio.acceptance_io import records
from jev_factorio.backends.mock import MockBackend
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.jev_client import MockJevClient
from jev_factorio.memory import CampaignMemory
from jev_factorio.research_log import ResearchLog, RunConfiguration, verify_run
from jev_factorio.skills import Plan, Step
from jev_factorio.wait_record_codec import MARKER, canonical, decode_jsonl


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


@pytest.mark.parametrize("phase, batches", [
    ("alternatives_exhausted_waiting", 1),
    ("alternative_batch_limit_waiting", 3),
])
def test_persistent_wait_deltas_leave_research_chain_intact(tmp_path, monkeypatch, phase, batches):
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

    feed = tmp_path / "dashboard.jsonl"
    with ResearchLog(research, RunConfiguration("mock", "hierarchical", "jev"),
                     environ={}) as sink, dashboard.EventWriter(feed) as writer:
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

        if phase == "alternative_batch_limit_waiting":
            # Leave one candidate unexamined after three one-candidate batches.
            batch = judgments.question_batch

            def one_candidate(state, candidates, max_bytes=32000, max_candidates=16):
                return batch(state, candidates[:1], max_bytes=max_bytes, max_candidates=1)

            monkeypatch.setattr(judgments, "question_batch", one_candidate)
            plans = [Plan(f"candidate-{i}", "bootstrap_mining", f"Candidate {i}",
                          (Step("walk_to_iron", "near", "iron-ore"),)) for i in range(4)]
            loop._work_candidates = lambda snapshot: (plans, "")
        dashboard.attach(loop, writer)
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

    assert request_counts == [batches] * 5 + [2 * batches]
    assert backend.actions == []
    assert [row["model_call"] for row in returned] == [True, False, False, False, False, True]
    assert all(row["persistent_recovery"]["phase"] == phase for row in returned[1:-1])
    raw = gameplay.read_bytes()
    physical = [json.loads(line) for line in raw.splitlines()]
    assert len(physical) == len(returned)
    assert MARKER not in physical[0] and physical[0]["model_call"] is True
    assert any(MARKER in row for row in physical[1:-1])
    assert MARKER not in physical[-1] and physical[-1]["model_call"] is True
    decoded = records(raw)
    assert canonical(decoded) == canonical(controller._json_safe(returned))

    raw_feed = feed.read_bytes()
    feed_events = decode_jsonl(raw_feed, "dashboard")
    indices = [i for i, event in enumerate(feed_events) if event["kind"] == "decision_recorded"]
    # Intervening telemetry counts toward the anchor window, so some waits
    # must re-anchor. Neither model decisions nor telemetry can be deltas.
    deltas = {i for i, line in enumerate(raw_feed.splitlines()) if MARKER in json.loads(line)}
    assert deltas and deltas < set(indices[1:-1])
    projected = [feed_events[i]["data"] for i in indices]
    expected = [dashboard.sanitize({"record": dashboard.project_record(row)}, writer.secrets)
                for row in returned]
    assert canonical(projected) == canonical(expected)
    assert all(data["record"]["persistent_recovery"]["phase"] == phase for data in projected)

    verified = verify_run(research)
    assert verified["complete"] is True and verified["outcome"] == "returned"
    events = [json.loads(line) for line in (research / "events.jsonl").read_text().splitlines()]
    assert verified["event_count"] == len(events)
    requests = [event["payload"] for event in events if event["event_type"] == "model_request"]
    assert len(requests) == len(client.requests) == 2 * batches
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
    assert [event["time"]["factorio_tick"] for event in decisions] == [0] * batches + [401] * batches
    assert all(event["payload"]["diagnostics"]["outcome"] == "low_choice_confidence"
               and event["payload"]["model_called"] is True for event in decisions)
    assert all(MARKER not in json.dumps(event["payload"]) for event in events)
