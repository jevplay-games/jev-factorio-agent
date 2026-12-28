"""Rollback admission must reconcile every retained async decision offline."""
from __future__ import annotations

import hashlib
import json
import socket

import pytest

from jev_factorio import jev_client, main
from jev_factorio.async_decision_archive import AsyncDecisionArchive
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.memory import CampaignMemory
from jev_factorio.operational_safety import safety_dir
from test_async_cli_lifecycle273 import (
    CountingBackend, LoopRecordingAsyncMock, _sidecar_bytes,
    _sync_resume_arguments, invoke, offline, patch_async_mock_client,
)


def digest(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        allow_nan=False).encode()).hexdigest()


@pytest.fixture
def campaign(tmp_path, monkeypatch, offline):
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **kw: pytest.fail("network access"))
    backend = CountingBackend()
    client = LoopRecordingAsyncMock()
    patch_async_mock_client(monkeypatch, client)
    monkeypatch.setattr(main, "make_backend", lambda *a, **kw: backend)
    checkpoint = tmp_path / "campaign.json"
    invoke(monkeypatch, "--backend", "mock", "--controller", "hierarchical",
           "--target", "bootstrap_mining", "--mock-model", "--async-decisions",
           "--checkpoint", checkpoint, "--steps", "4", "--tick-seconds", "0")
    raw = checkpoint.read_bytes()
    data = json.loads(raw)
    memory = CampaignMemory.from_bytes(raw, data["session_id"], "bootstrap_mining")
    validator = object.__new__(HierarchicalLoop)
    validator.memory = memory
    entries = validator._async_settlement_entries()
    lineages = validator._async_plan_lineage_entries()
    assert len(entries) >= 2 and len(client.evaluate_loop_ids) >= 2
    assert all(entry["disposition"] == "selected" for entry in entries)
    assert {entry["archive_id"] for entry in entries} == {
        entry["archive_id"] for entry in lineages}
    assert memory.active_plan is None and memory.async_decision is None
    safety = safety_dir(checkpoint)
    archive = AsyncDecisionArchive(safety / "decision-archives")
    records = {record["archive_id"]: record for record in archive.records()}
    assert all(archive.load_settlement(records[entry["archive_id"]]) == entry
               for entry in entries)
    return checkpoint, memory, entries, archive, records


def snapshot(checkpoint):
    return checkpoint.read_bytes(), _sidecar_bytes(safety_dir(checkpoint))


def reject_before_construction(monkeypatch, checkpoint, capsys, message):
    before = snapshot(checkpoint)
    with pytest.raises(ValueError, match=message):
        main._preflight_sync_async_rollback(checkpoint, "bootstrap_mining")
    assert snapshot(checkpoint) == before

    def forbidden(*args, **kwargs):
        pytest.fail("rollback constructed a backend or provider")
    monkeypatch.setattr(main, "make_backend", forbidden)
    monkeypatch.setattr(jev_client, "MockJevClient", forbidden)
    monkeypatch.setattr(jev_client, "make_async_client", forbidden)
    with pytest.raises(SystemExit) as error:
        invoke(monkeypatch, *_sync_resume_arguments(checkpoint))
    assert error.value.code == 2
    assert "blocked by unresolved or invalid async decision state" in capsys.readouterr().err
    assert snapshot(checkpoint) == before


def test_earlier_conflicting_marker_rejected_with_latest_intact(campaign, monkeypatch, capsys):
    checkpoint, _, entries, archive, records = campaign
    earlier, latest = entries[0], entries[-1]
    old_record, latest_record = records[earlier["archive_id"]], records[latest["archive_id"]]
    latest_path = archive._settlement_path(latest["archive_id"])
    latest_before = latest_path.read_bytes()
    # Produce a well-formed, archive-bound marker with a conflicting disposition.
    conflicting = AsyncDecisionArchive.settlement_entry(
        old_record, disposition="no_action", wal_state=earlier["wal_state"],
        wal_phase=earlier["wal_phase"], wal_record_sha256=earlier["wal_record_sha256"])
    archive._settlement_path(earlier["archive_id"]).unlink()
    archive.store_settlement(old_record, conflicting)
    assert archive.load_settlement(old_record) == conflicting
    assert archive.load_settlement(latest_record) == latest
    assert latest_path.read_bytes() == latest_before
    reject_before_construction(monkeypatch, checkpoint, capsys,
                               "settlement marker differs from checkpoint history")
    assert latest_path.read_bytes() == latest_before


@pytest.mark.parametrize("remove_earlier_marker", [False, True])
def test_agreeing_dispositions_admit_sync_without_repair(campaign, monkeypatch, remove_earlier_marker):
    checkpoint, _, entries, archive, records = campaign
    earlier = entries[0]
    marker = archive._settlement_path(earlier["archive_id"])
    if remove_earlier_marker:
        marker.unlink()
    assert archive.load_settlement(records[entries[-1]["archive_id"]]) == entries[-1]
    before = snapshot(checkpoint)
    backend = CountingBackend()
    monkeypatch.setattr(main, "make_backend", lambda *a, **kw: backend)
    invoke(monkeypatch, *_sync_resume_arguments(checkpoint))
    assert backend.actions == [] and backend.tick == 0
    assert snapshot(checkpoint) == before
    assert marker.exists() is not remove_earlier_marker


def test_selected_decision_requires_its_own_lineage(campaign, monkeypatch, capsys):
    checkpoint, memory, entries, _, _ = campaign
    row = next(row for row in memory.history if row.get("kind") == "async_plan_lineage")
    row["entries"] = [entry for entry in row["entries"]
                      if entry["archive_id"] != entries[0]["archive_id"]]
    assert any(entry["archive_id"] == entries[-1]["archive_id"] for entry in row["entries"])
    row["entries_sha256"] = digest(row["entries"])
    memory.save(checkpoint)
    reject_before_construction(monkeypatch, checkpoint, capsys,
                               "Selected async settlement lacks its checkpoint plan lineage")
