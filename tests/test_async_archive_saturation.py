"""Offline controls for immutable async decision archive saturation."""
import asyncio
import copy

import pytest

import jev_factorio.async_decision_archive as archive_module
from jev_factorio.async_decision_archive import AsyncDecisionArchive, AsyncDecisionArchiveBusy
from jev_factorio.skills import Plan, Step
from test_async_controller import _controller


def _recurring(loop):
    plan = Plan(
        "recurring:walk", "bootstrap_mining", "Walk to currently observed coal",
        (Step("walk_to_coal", "near", "coal"),),
    )
    loop._work_candidates = lambda snapshot: ([plan], "")


def _settlements(loop):
    return copy.deepcopy([row for row in loop.memory.history
                          if row.get("kind") == "async_decision_settled"])


def test_full_archive_blocks_new_decisions_before_send_and_dispatch_after_restart(
        tmp_path, monkeypatch):
    capacity = 3
    monkeypatch.setattr(archive_module, "MAX_ARCHIVE_RECORDS", capacity)
    loop, backend, client = _controller(tmp_path)
    _recurring(loop)
    actions = []
    act = backend.act

    def track_action(*args, **kwargs):
        actions.append((args, kwargs))
        return act(*args, **kwargs)

    monkeypatch.setattr(backend, "act", track_action)

    async def run():
        for count in range(1, capacity + 1):
            result = await loop.step_async()
            assert result["verified"] is True
            assert client.calls == count
            assert len(actions) == count
            assert len(loop._async_archive.records()) == count
            backend.at_resource = None
            backend.tick += 1

        records = loop._async_archive.records()
        request_ids = {record["request_id"] for record in records}
        assert len(request_ids) == capacity
        assert all(record["identity"]["request_id"] == record["request_id"]
                   and record["selector"]["request_id"] == record["request_id"]
                   for record in records)
        settlements = _settlements(loop)
        assert len(settlements) == 1
        entries = settlements[0]["entries"]
        assert {entry["archive_id"] for entry in entries} == {
            record["archive_id"] for record in records}
        assert all(loop._async_archive.load_settlement(record) in entries for record in records)
        directory = loop._async_archive.directory
        evidence = {p.name: p.read_bytes() for p in directory.iterdir()
                    if p.suffix in {".json", ".settled"}}
        attempted = []

        async def rejected_attempt(controller):
            store = controller._async_archive.store

            def capture(record):
                attempted.append(copy.deepcopy(record))
                return store(record)

            monkeypatch.setattr(controller._async_archive, "store", capture)
            result = await controller.step_async()
            assert result["action"] == "observe"
            assert "bounded record capacity" in result["outcome"]
            assert result["model_call"] is False
            assert client.calls == capacity
            assert len(actions) == capacity
            assert controller.memory.async_decision is None
            assert _settlements(controller) == settlements
            assert {p.name: p.read_bytes() for p in directory.iterdir()
                    if p.suffix in {".json", ".settled"}} == evidence
            assert controller._async_archive.records() == records

        await rejected_attempt(loop)
        resumed, _, _ = _controller(tmp_path, backend=backend, client=client, resume=True)
        _recurring(resumed)
        await rejected_attempt(resumed)
        assert len(attempted) == 2
        assert all(record["request_id"] not in request_ids for record in attempted)
        assert all(record["identity"]["request_id"] == record["request_id"]
                   and record["selector"]["request_id"] == record["request_id"]
                   for record in attempted)

    asyncio.run(run())


def test_full_archive_reuses_exact_record_but_rejects_conflicting_content(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_module, "MAX_ARCHIVE_RECORDS", 1)
    loop, _, client = _controller(tmp_path)
    _recurring(loop)
    assert asyncio.run(loop.step_async())["verified"] is True
    assert client.calls == 1
    record, = loop._async_archive.records()
    body = {key: value for key, value in record.items() if key != "record_sha256"}
    pointer = loop._async_archive.pointer(record)
    marker = loop._async_archive.load_settlement(record)
    history = _settlements(loop)
    reopened = AsyncDecisionArchive(loop._async_archive.directory)
    assert reopened.load(pointer) == record
    assert reopened.store(body) == pointer
    conflicting = copy.deepcopy(body)
    conflicting["selector"]["source_revision"]["commit"] = "c" * 40
    with pytest.raises(AsyncDecisionArchiveBusy, match="cannot be replaced"):
        reopened.store(conflicting)
    assert reopened.load(pointer) == record
    assert reopened.load_settlement(record) == marker
    assert _settlements(loop) == history
    assert client.calls == 1
