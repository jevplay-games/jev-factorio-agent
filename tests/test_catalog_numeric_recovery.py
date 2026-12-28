"""Numeric catalog values remain safe through reads and dashboard polling."""
import json

import pytest

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import EventWriter, Monitor


def catalog():
    return {
        "schema": rc.SCHEMA, "version": "2.0.77", "mods": {},
        "technologies": {"rocket-silo": {
            "count": 10, "trigger": {"type": "craft-item", "item": "gear", "count": 2}}},
        "state": {"tick": 1, "researched": [], "current": "rocket-silo", "progress": 0.5},
    }


def set_number(raw, field, value):
    if field == "count":
        raw["technologies"]["rocket-silo"]["count"] = value
    elif field == "trigger":
        raw["technologies"]["rocket-silo"]["trigger"]["count"] = value
    else:
        raw["state"]["progress"] = value


def number(parsed, field):
    if field == "count":
        return parsed["technologies"]["rocket-silo"]["count"]
    if field == "trigger":
        return parsed["technologies"]["rocket-silo"]["trigger"].get("count")
    return parsed["state"]["progress"]


@pytest.mark.parametrize("field", ["count", "trigger", "progress"])
@pytest.mark.parametrize("value, expected", [
    (10**399, None), (-(10**399), None), (True, None), (False, None),
    (float("nan"), None), (float("inf"), None), (float("-inf"), None),
    (-1, None), (0, 0), (0.5, 0.5),
])
def test_numeric_values_parse_and_read(tmp_path, field, value, expected):
    raw = catalog()
    set_number(raw, field, value)
    assert number(rc.parse(raw), field) == expected
    path = tmp_path / rc.FILENAME
    path.write_text(json.dumps(raw))
    assert number(rc.read(path), field) == expected


@pytest.mark.parametrize("field", ["count", "trigger", "progress"])
def test_monitor_polls_large_numeric_sidecar_and_recovers(tmp_path, field):
    events, path = tmp_path / "events.jsonl", tmp_path / rc.FILENAME
    raw = catalog()
    set_number(raw, field, 10**399)
    path.write_text(json.dumps(raw))
    with EventWriter(events) as writer:
        writer.emit("run_started", 1, target="initial")
        monitor = Monitor(events, research=path)
        monitor.poll()
        snapshot = monitor.snapshot()
        assert snapshot["view"]["target"] == "initial"
        assert snapshot["view"]["research"]["status"] == "ok"
        assert number({"technologies": monitor.research_tree.catalog["technologies"],
                       "state": monitor.research_state}, field) is None
        if field == "progress":
            assert snapshot["view"]["research"]["current"]["progress"] is None
        writer.emit("goals", 3, goal="next-goal")
        replacement = catalog()
        replacement["state"]["progress"] = 0.25
        rc.write(path, replacement)
        monitor.poll()
        snapshot = monitor.snapshot()
        assert snapshot["view"]["goal"] == "next-goal"
        assert snapshot["view"]["target"] == "initial"
        assert snapshot["view"]["research"]["status"] == "ok"
        assert snapshot["view"]["research"]["current"]["progress"] == 0.25
        assert number(monitor.research_tree.catalog, field) == number(rc.parse(replacement), field)
