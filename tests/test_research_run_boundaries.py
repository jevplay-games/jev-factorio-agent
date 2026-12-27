"""Research completeness and milestones belong to the event run that supplied them."""
import pytest

from jev_factorio import research_catalog
from jev_factorio.dashboard import EventWriter, Monitor, project_state
from test_research_catalog import DATA_20, raw_catalog


def observe(writer, tick, researched, version="2.0.77"):
    writer.emit("observation", 2, state=project_state({
        "tick": tick, "session_id": "session", "world_kind": "fle",
        "game_version": version, "researched": researched,
        "factory": {"research": None, "research_progress": None},
    }))


def research(monitor):
    return monitor.snapshot()["view"]["research"]


@pytest.mark.parametrize("boundary", ["new-run", "rotation"])
def test_incomplete_evidence_is_scoped_to_event_run(tmp_path, boundary):
    path = tmp_path / "events.jsonl"
    catalog_path = tmp_path / research_catalog.FILENAME
    research_catalog.write(catalog_path, raw_catalog(DATA_20, researched=[]))
    monitor = Monitor(path, research=catalog_path)

    with EventWriter(path) as first:
        first.emit("run_started", 2)
        observe(first, 10, [])
        observe(first, 11, ["rocket-silo"])
        first.emit("observation", 2, state={"tick": 12, "researched": None})
        monitor.poll()
        assert research(monitor)["status"] == "observation incomplete"
        assert research(monitor)["current"] is None
        assert monitor.research_seen == {"rocket-silo": 11}

    if boundary == "rotation":
        path.rename(tmp_path / "events.old")
    with EventWriter(path) as second:
        second.emit("run_started", 2)
        second.emit("cycle_started", 2)
        monitor.poll()
        summary = research(monitor)
        assert summary["status"] == "ok"
        assert summary["source"] == "catalog"
        assert summary["version_identity"] == "catalog-only"
        assert summary["current"]["name"] == "electronics"
        assert monitor.research_seen is None
        assert monitor.research_seen_version is None
        rocket = next(row for row in monitor.snapshot()["view"]["milestones"] if row["key"] == "rocket-silo")
        assert rocket["state"] != "done"

        observe(second, 20, [], "1.1.110")
        monitor.poll()
        assert research(monitor)["status"] == "version mismatch"
        assert monitor.research_seen == {}
        assert monitor.research_seen_version == "1.1.110"

        observe(second, 21, ["electronics"])
        monitor.poll()
        summary = research(monitor)
        assert summary["status"] == "ok"
        assert summary["source"] == "telemetry"
        assert summary["version_identity"] == "matched"
        assert summary["current"]["name"] == "automation-science-pack"
        assert monitor.research_seen == {"electronics": None}
        rocket = next(row for row in monitor.snapshot()["view"]["milestones"] if row["key"] == "rocket-silo")
        assert rocket["state"] != "done"


def test_current_run_incomplete_and_reconstruction_gap_remain_until_coherent(tmp_path):
    path = tmp_path / "events.jsonl"
    catalog_path = tmp_path / research_catalog.FILENAME
    research_catalog.write(catalog_path, raw_catalog(DATA_20, researched=[]))
    monitor = Monitor(path, research=catalog_path)
    with EventWriter(path) as writer:
        writer.emit("run_started", 2)
        observe(writer, 10, ["electronics"])
        writer.emit("observation", 2, state={"tick": 11})
        writer.emit("cycle_started", 2)
        monitor.poll()
        assert research(monitor)["status"] == "observation incomplete"
        assert research(monitor)["source"] == "telemetry-history"
        assert research(monitor)["current"] is None
        assert monitor.research_seen == {"electronics": None}

        observe(writer, 12, ["electronics"])
        monitor.poll()
        assert research(monitor)["current"]["name"] == "automation-science-pack"

        with path.open("a") as stream:
            stream.write("{invalid json}\n")
        writer.emit("cycle_started", 2)
        monitor.poll()
        assert research(monitor)["status"] == "observation incomplete"
        assert research(monitor)["current"] is None
        assert monitor.research_seen == {"electronics": None}

        observe(writer, 13, ["electronics"])
        monitor.poll()
        assert research(monitor)["status"] == "ok"
        assert research(monitor)["current"]["name"] == "automation-science-pack"


def test_replacing_feed_with_same_run_id_clears_old_incompleteness(tmp_path):
    path = tmp_path / "events.jsonl"
    catalog_path = tmp_path / research_catalog.FILENAME
    research_catalog.write(catalog_path, raw_catalog(DATA_20, researched=[]))
    monitor = Monitor(path, research=catalog_path)
    with EventWriter(path) as writer:
        writer.emit("run_started", 2)
        writer.emit("observation", 2, state={"tick": 1})
        monitor.poll()
        assert research(monitor)["status"] == "observation incomplete"
        # Keep the writer's run ID while truncating its feed.
        path.write_text("")
        monitor.poll()
        writer.emit("cycle_started", 2)
        monitor.poll()
        assert research(monitor)["status"] == "ok"
        assert research(monitor)["source"] == "catalog"
        assert research(monitor)["current"]["name"] == "electronics"


@pytest.mark.parametrize("boundary", ["new-run", "rotation"])
def test_damaged_new_feed_prefix_remains_incomplete(tmp_path, boundary):
    path = tmp_path / "events.jsonl"
    catalog_path = tmp_path / research_catalog.FILENAME
    research_catalog.write(catalog_path, raw_catalog(DATA_20, researched=[]))
    monitor = Monitor(path, research=catalog_path)
    with EventWriter(path) as first:
        first.emit("run_started", 2)
        first.emit("observation", 2, state={"tick": 1})
        monitor.poll()
    if boundary == "rotation":
        path.rename(tmp_path / "old.jsonl")
    with EventWriter(path) as second:
        with path.open("a") as stream:
            stream.write("{invalid json}\n")
        second.emit("run_started", 2)
        monitor.poll()
        assert research(monitor)["status"] == "observation incomplete"
        assert research(monitor)["source"] == "unknown"
        assert research(monitor)["current"] is None
        observe(second, 2, ["electronics"])
        monitor.poll()
        assert research(monitor)["status"] == "ok"
        assert research(monitor)["current"]["name"] == "automation-science-pack"
