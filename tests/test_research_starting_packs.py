"""Starting milestones require explicit evidence from the catalog."""
import pytest

from jev_factorio import research_catalog as rc
from test_research_catalog import DATA_11, DATA_20, raw_catalog


def milestones(raw, researched=(), seen=None):
    tree = rc.Tree(rc.parse(raw))
    return tree.summary(set(researched), None, None, seen or {})["milestones"]


@pytest.mark.parametrize("table", ["absent", None, {}, {"alpha": {"from_start": False}}])
def test_legacy_pack_metadata_does_not_complete_a_same_named_technology(table):
    raw = {
        "schema": rc.SCHEMA, "version": "1.1.110", "mods": {},
        "technologies": {
            "alpha": {"ingredients": [{"name": "alpha"}], "essential": True},
            "rocket-silo": {"prerequisites": ["alpha"]},
        },
    }
    if table != "absent":
        raw["science_packs"] = table
    pending = milestones(raw, seen={"alpha": 13})
    assert [(m["key"], m["state"], m["tick"]) for m in pending] == [("alpha", "pending", None)]
    completed = milestones(raw, ["alpha"], {"alpha": 13})
    assert [(m["key"], m["state"], m["tick"]) for m in completed] == [("alpha", "done", 13)]


def test_explicit_false_and_multiple_starting_packs_and_unlocker():
    raw = {
        "schema": rc.SCHEMA, "version": "1.1.110", "mods": {},
        "technologies": {
            "unlock-blue": {"ingredients": [{"name": "a-red"}, {"name": "b-green"}]},
            "rocket-silo": {"prerequisites": ["unlock-blue"],
                            "ingredients": [{"name": "c-blue"}, {"name": "d-unknown"}]},
        },
        "science_packs": {
            "a-red": {"from_start": True},
            "b-green": {"from_start": True, "unlocked_by": ["unlock-blue"]},
            "c-blue": {"from_start": False, "unlocked_by": ["unlock-blue"]},
            "d-unknown": {"from_start": False},
        },
    }
    pending = milestones(raw, seen={"unlock-blue": 42})
    assert [(m["key"], m["state"], m["tick"]) for m in pending] == [
        ("a-red", "done", None), ("b-green", "done", None),
        ("unlock-blue", "pending", None), ("rocket-silo", "pending", None),
    ]
    completed = milestones(raw, ["unlock-blue", "rocket-silo"], {"unlock-blue": 42, "rocket-silo": 99})
    assert [(m["key"], m["state"], m["tick"]) for m in completed] == [
        ("a-red", "done", None), ("b-green", "done", None),
        ("unlock-blue", "done", 42), ("rocket-silo", "done", 99),
    ]


@pytest.mark.parametrize("data, expected", [
    (DATA_11, [("automation-science-pack", "done", None),
               ("logistic-science-pack", "done", 42),
               ("chemical-science-pack", "pending", None), ("rocket-silo", "pending", None)]),
    (DATA_20, [("automation-science-pack", "done", 11),
               ("logistic-science-pack", "done", 42),
               ("chemical-science-pack", "pending", None), ("rocket-silo", "pending", None)]),
])
def test_existing_base_game_fixtures_keep_milestone_states_and_ticks(data, expected):
    raw = raw_catalog(data)
    rows = milestones(raw, ["automation-science-pack", "logistic-science-pack"],
                      {"automation-science-pack": 11, "logistic-science-pack": 42})
    assert [(m["key"], m["state"], m["tick"]) for m in rows] == expected
