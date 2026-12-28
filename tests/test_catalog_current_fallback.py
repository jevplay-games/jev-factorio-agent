"""Catalog-only research must distinguish idle from an unknown current topic."""
import pytest

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import EventWriter, Monitor


def catalog(current):
    return {
        "schema": rc.SCHEMA, "version": "2.0.77", "mods": {},
        "technologies": {
            "trigger": {"trigger": {"type": "craft-item", "item": "gear"}},
            "ordinary": {},
            "rocket-silo": {"prerequisites": ["trigger", "ordinary"]},
        },
        "state": {"tick": 10, "researched": [], "current": current, "progress": 0.4},
    }


@pytest.mark.parametrize("bad_current", ["other-technology", 42, {}, [], False, ""])
def test_ambiguous_sidecar_current_and_replacement(tmp_path, bad_current):
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / "events"
    raw = catalog(bad_current)
    # Existing parser clients still see unknown names as None.
    assert rc.parse(raw)["state"]["current"] is None
    rc.write(sidecar, raw)
    assert rc.read(sidecar)["state"] is None
    with EventWriter(events):
        pass
    monitor = Monitor(events, research=sidecar)
    monitor.poll()
    assert monitor.research_status == "ok"
    assert "trigger" in monitor.research_tree.path
    assert monitor.snapshot()["view"]["research"]["status"] == "no research state"

    rc.write(sidecar, catalog("ordinary"))
    monitor.poll()
    ordinary = monitor.snapshot()["view"]["research"]
    assert ordinary["source"] == "catalog"
    assert ordinary["current"]["name"] == "ordinary"
    assert ordinary["current"]["progress"] == 0.4

    rc.write(sidecar, catalog(None))
    monitor.poll()
    idle = monitor.snapshot()["view"]["research"]
    assert idle["current"]["name"] == "trigger"
    assert idle["current"]["progress"] is None

    rc.write(sidecar, raw)
    monitor.poll()
    assert monitor.snapshot()["view"]["research"]["status"] == "no research state"


def test_missing_current_is_legacy_idle(tmp_path):
    raw = catalog(None)
    del raw["state"]["current"]
    sidecar, events = tmp_path / rc.FILENAME, tmp_path / "events"
    rc.write(sidecar, raw)
    assert rc.read(sidecar)["state"]["current"] is None
    with EventWriter(events):
        pass
    monitor = Monitor(events, research=sidecar)
    monitor.poll()
    assert monitor.snapshot()["view"]["research"]["current"]["name"] == "trigger"
