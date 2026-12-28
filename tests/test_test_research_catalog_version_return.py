"""Exercise catalog replacement and version-bound research through one monitor."""
import copy
import json

from jev_factorio import research_catalog
from jev_factorio.dashboard import EventWriter, Monitor, project_state
from test_research_catalog import DATA_20, raw_catalog


def test_monitor_research_catalog_version_change_invalid_and_return(tmp_path):
    events = tmp_path / "events.jsonl"
    sidecar = tmp_path / research_catalog.FILENAME
    data = copy.deepcopy(DATA_20)
    data["technology"]["finite-formula"] = {
        "prerequisites": ["electronics"],
        "unit": {"count_formula": "100*L", "time": 5, "ingredients": []},
        "max_level": 10,
    }
    data["technology"]["automation-science-pack"]["prerequisites"] = ["finite-formula"]
    matching = raw_catalog(data, researched=["rocket-silo"])
    # raw_catalog models the exporter but does not copy max_level.
    matching["technologies"]["finite-formula"]["max_level"] = 10
    other = copy.deepcopy(matching)
    other["version"] = "1.1.110"
    other["mods"] = {"base": "1.1.110"}
    research_catalog.write(sidecar, matching)

    with EventWriter(events) as writer:
        monitor = Monitor(events, research=sidecar)

        def observe(tick, version, completed, current=None, progress=None):
            writer.emit("observation", 2, state=project_state({
                "session_id": "catalog-return", "world_kind": "mock", "tick": tick,
                "game_version": version, "researched": completed,
                "factory": {"research": current, "research_progress": progress},
            }))

        def poll():
            monitor.poll()
            return monitor.snapshot()["view"]["research"]

        observe(10, "2.0.77", ["electronics"])
        initial = poll()
        assert (initial["status"], initial["source"], initial["version_identity"]) == (
            "ok", "telemetry", "matched")
        assert initial["path_done"] == 1
        assert initial["path_total"] == 8  # Includes the finite formula prerequisite.
        assert initial["current"] is None  # Trigger is gated by that prerequisite.

        research_catalog.write(sidecar, other)
        mismatch = poll()
        assert mismatch == {"status": "version mismatch", "version": "1.1.110",
                            "observed_version": "2.0.77"}

        # This completion has the same name in both catalogs, but belongs to 1.1.
        observe(20, "1.1.110", ["electronics", "finite-formula", "automation-science-pack"])
        other_view = poll()
        assert (other_view["status"], other_view["source"], other_view["version_identity"]) == (
            "ok", "telemetry", "matched")
        assert other_view["path_done"] == 3
        assert monitor.research_seen["automation-science-pack"] is None

        invalid = copy.deepcopy(other)
        invalid["science_packs"] = ["not-a-pack-table"]
        # The catalog writer validates inputs, so simulate an external bad replacement.
        sidecar.write_text(json.dumps(invalid))
        assert poll() == {"status": "invalid"}

        research_catalog.write(sidecar, matching)
        mismatch = poll()
        assert mismatch == {"status": "version mismatch", "version": "2.0.77",
                            "observed_version": "1.1.110"}

        observe(30, "2.0.77", ["electronics", "finite-formula"])
        restored = poll()
        assert "automation-science-pack" not in monitor.research_seen
        assert (restored["status"], restored["source"], restored["version_identity"]) == (
            "ok", "telemetry", "matched")
        assert restored["path_total"] == 8 and restored["path_done"] == 2
        milestone = next(row for row in monitor.snapshot()["view"]["milestones"]
                         if row["key"] == "automation-science-pack")
        assert milestone["state"] == "next" and milestone["tick"] is None
        assert restored["current"]["name"] == "automation-science-pack"
        assert restored["current"]["on_path"] is True
        assert restored["current"]["progress"] is None
        assert restored["current"]["trigger"] == {
            "type": "craft-item", "item": "iron-gear-wheel", "count": 10}

        # The trigger remains eligible, but an ordinary current topic wins.
        observe(31, "2.0.77", ["electronics", "finite-formula"], "automation", 0.42)
        current = poll()
        assert (current["status"], current["source"], current["version_identity"]) == (
            "ok", "telemetry", "matched")
        assert current["path_done"] == 2
        assert current["current"]["name"] == "automation"
        assert current["current"]["progress"] == 0.42
        assert current["current"]["trigger"] is None
