"""Deep research chains must be safe regardless of export order."""
import pytest

from jev_factorio import research_catalog as rc
from jev_factorio.dashboard import EventWriter, Monitor, project_state


@pytest.mark.parametrize("reverse", [False, True])
def test_maximum_chain_and_sidecar_poll(tmp_path, reverse):
    count = rc.MAX_TECHNOLOGIES
    names = [f"tech-{i}" for i in range(count - 1)] + ["rocket-silo"]
    entries = []
    for i, name in enumerate(names):
        row = {"prerequisites": [names[i - 1]] if i else [],
               "ingredients": [{"name": "red"}, {"name": "blue"}] if not i else [],
               "trigger": {"type": "craft-item"} if i else None}
        entries.append((name, row))
    raw = {"schema": rc.SCHEMA, "version": "2.0.77", "mods": {},
           "technologies": dict(reversed(entries) if reverse else entries),
           "science_packs": {"red": {"from_start": True}}}
    tree = rc.Tree(rc.parse(raw))
    assert [tree.depth(n) for n in names] == list(range(count))
    assert tree.packs == ["red", "blue"]
    assert all(tree.tier(n) == 1 for n in names)
    assert tree.goals == ["rocket-silo"]
    summary = tree.summary(set(names[:2]), None, None, {})
    assert (summary["path_done"], summary["path_total"]) == (2, count)
    assert summary["tiers"] == [{"pack": "blue", "title": "Blue", "done": 2, "total": count}]

    sidecar, events = tmp_path / rc.FILENAME, tmp_path / "events"
    rc.write(sidecar, raw)
    with EventWriter(events) as writer:
        writer.emit("observation", 2, state=project_state({
            "tick": 1, "game_version": "2.0.77", "researched": names[:2]}))
    monitor = Monitor(events, research=sidecar)
    monitor.poll()
    research = monitor.snapshot()["view"]["research"]
    assert research["status"] == "ok"
    assert (research["path_done"], research["path_total"]) == (2, count)
    assert research["tiers"] == summary["tiers"]


def test_cycles_unknown_parents_and_inherited_tiers():
    raw = {"schema": rc.SCHEMA, "version": "2.0.77", "mods": {},
           "technologies": {
               "a": {"prerequisites": ["b", "missing"]},
               "b": {"prerequisites": ["a", "root"]},
               "root": {"ingredients": [{"name": "blue"}]},
               "other": {"ingredients": [{"name": "red"}]},
               "rocket-silo": {"prerequisites": ["a"]}},
           "science_packs": {"red": {"from_start": True}}}
    tree = rc.Tree(rc.parse(raw))
    assert tree.packs == ["red", "blue"]
    assert [tree.depth(n) for n in ("a", "b", "root", "rocket-silo")] == [2, 1, 0, 3]
    assert [tree.tier(n) for n in ("a", "b", "root", "rocket-silo")] == [1, 1, 1, 1]
    assert tree.depth("missing") == tree.tier("missing") == 0
