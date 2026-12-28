"""Matched offline useful-work controls for public sync and async steps."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from collections.abc import Mapping
from dataclasses import asdict

from jev_factorio.backends.mock import MockBackend
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.jev_client import AsyncMockJevClient, MockJevClient


SOURCE = {"commit": "a" * 40, "source_sha256": "b" * 64}
ACTIONS = ["walk_to_coal", "mine_coal", "walk_to_iron",
           "place_burner_drill", "fuel_drill"]


def gameplay(backend):
    state = asdict(backend.observe())
    # Each independently created world has its own incidental session identity.
    state.pop("session_id")
    return {"snapshot": state, "coal_left": backend.coal_left,
            "at_resource": backend.at_resource}


class RecordingBackend(MockBackend):
    def __init__(self):
        super().__init__()
        self.dispatches = []

    def act(self, action):
        before = gameplay(self)
        outcome = super().act(action)
        self.dispatches.append((action, before, outcome, gameplay(self)))
        return outcome


class SyncMock(MockJevClient):
    def __init__(self, evaluations):
        self.evaluations = evaluations

    def evaluate(self, state, questions):
        answer = super().evaluate(state, questions)
        self.evaluations.append((deepcopy(questions), deepcopy(answer)))
        return answer


def plain(value):
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [plain(item) for item in value]
    return value


class AsyncMock(AsyncMockJevClient):
    def __init__(self, evaluations):
        self.evaluations = evaluations
        self.owner = None
        self.closed = False

    async def evaluate(self, state, questions, **kwargs):
        self.owner = asyncio.get_running_loop()
        result = await super().evaluate(state, questions, **kwargs)
        self.evaluations.append((deepcopy(questions), plain(result.answers)))
        return result

    async def aclose(self):
        assert self.owner is None or self.owner is asyncio.get_running_loop()
        self.closed = True
        await super().aclose()


def record(result):
    # Compare gameplay and decisions, retaining ticks and all semantic fields.
    fields = ("tick", "goal", "target", "status", "reason", "action",
              "outcome", "verified", "completed_goals", "state", "after_state")
    result_source = result
    result = {key: deepcopy(result[key]) for key in fields}
    for key in ("state", "after_state"):
        result[key].pop("session_id")
    decision = result_source.get("decision")
    result["selected_plan"] = decision["plan_id"] if decision else None
    return result


async def run_world(path, *, asynchronous, resume):
    path.mkdir()
    backend = RecordingBackend()
    evaluations = []
    checkpoint = path / "campaign.json"
    results, counts = [], []

    def controller(reopen):
        client = AsyncMock(evaluations) if asynchronous else SyncMock(evaluations)
        loop = HierarchicalLoop(
            backend, jev=client, policy="jev", target="bootstrap_mining",
            checkpoint=str(checkpoint), resume_controller=reopen,
            tick_seconds=0, async_decisions=asynchronous,
        )
        loop.provenance["code_revision"] = SOURCE
        return loop, client

    loop, client = controller(False)
    try:
        for index in range(len(ACTIONS)):
            result = await loop.step_async() if asynchronous else loop.step()
            results.append(record(result))
            counts.append((len(evaluations), len(backend.dispatches)))
            assert result["verified"] is True
            assert loop.memory.pending is None
            assert loop.memory.attempt is None
            if resume and index == 1:
                assert checkpoint.is_file()
                if asynchronous:
                    assert len(loop._async_archive.records()) == 1
                    safety = checkpoint.with_name(checkpoint.name + ".safety")
                    sidecars = [safety / "provider.json", safety / "provider-decisions.json"]
                    sidecars += sorted((safety / "decision-archives").glob("*.json"))
                    assert len(sidecars) > 2
                    saved_sidecars = {p: p.read_bytes() for p in sidecars}
                    await loop.aclose_async_provider()
                    assert client.closed
                loop, client = controller(True)
                if asynchronous:
                    # Reopen the original archive and WAL with the checkpoint.
                    assert len(loop._async_archive.records()) == 1
                    assert {p: p.read_bytes() for p in sidecars} == saved_sidecars
        if asynchronous:
            records = loop._async_archive.records()
            assert len(records) == len(evaluations)
            assert all(loop._async_lease_from_record(row).inspect().state == "consumed"
                       for row in records)
    finally:
        if asynchronous and not client.closed:
            await loop.aclose_async_provider()
            assert client.closed

    return {"results": results, "evaluations": evaluations,
            "dispatches": backend.dispatches, "counts": counts,
            "final": gameplay(backend)}


def test_useful_work_parity_with_and_without_clean_resume(tmp_path):
    async def exercise():
        uninterrupted = []
        resumed = []
        for asynchronous in (False, True):
            name = "async" if asynchronous else "sync"
            uninterrupted.append(await run_world(tmp_path / (name + "-continuous"),
                                                 asynchronous=asynchronous, resume=False))
            resumed.append(await run_world(tmp_path / (name + "-resumed"),
                                           asynchronous=asynchronous, resume=True))
        return uninterrupted, resumed

    uninterrupted, resumed = asyncio.run(exercise())
    sync = uninterrupted[0]
    assert [row["action"] for row in sync["results"]] == ACTIONS
    assert [row[0] for row in sync["dispatches"]] == ACTIONS
    assert [row["selected_plan"] for row in sync["results"]] == [
        "stockpile_fuel:coal:5", None, "build:iron-drill", None, "fuel:iron-drill"]
    assert sync["counts"] == [(1, 1), (1, 2), (2, 3), (2, 4), (3, 5)]
    assert sync["final"]["snapshot"]["inventory"]["coal"] == 0
    assert sync["final"]["snapshot"]["drill_fuel"] == 5
    assert "burner-mining-drill@iron-ore" in sync["final"]["snapshot"]["placed_entities"]
    assert uninterrupted[1] == sync
    assert resumed[0] == sync
    assert resumed[1] == sync
