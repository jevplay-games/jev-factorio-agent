"""A recipe lookup scans current technology effects at most once."""
import pytest

from jev_factorio.planning.catalog import Catalog
from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.state import GameSnapshot


class CountedTechnologies(dict):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.scans = 0

    def items(self):
        self.scans += 1
        return super().items()


def make_planner(enabled=False, researched=None, technologies=None):
    recipe = {"name": "widget", "category": "crafting", "enabled": enabled,
              "ingredients": [], "products": [{"name": "widget", "amount": 1}]}
    techs = CountedTechnologies(technologies or {})
    catalog = Catalog("2.0.77", {"widget": recipe}, techs, {}, {})
    state = GameSnapshot(researched=researched, factory={"entities": {}, "produced": {}})
    return FactoryPlanner(catalog, state, "test"), recipe, techs


def technology(recipe="widget", **changes):
    return {"enabled": True, "prerequisites": [], "trigger": None,
            "effects": [{"type": "unlock-recipe", "recipe": recipe}], **changes}


def test_enabled_recipe_never_scans_technologies():
    planner, recipe, techs = make_planner(enabled=True, technologies={"a": technology()})
    assert planner._recipe("widget", ("item:widget",)) == (recipe, None)
    assert techs.scans == 0


def test_completed_unlock_scans_once_without_research():
    planner, recipe, techs = make_planner(researched=["b"], technologies={"b": technology()})
    assert planner._recipe("widget", ()) == (recipe, None)
    assert techs.scans == 1


def test_missing_unlock_scans_once_and_preserves_error():
    planner, _, techs = make_planner(technologies={"a": technology("other")})
    with pytest.raises(ValueError, match="^No native technology unlocks widget$"):
        planner._recipe("widget", ())
    assert techs.scans == 1


def test_multiple_unlocks_choose_sorted_first_and_forward_path(monkeypatch):
    planner, recipe, techs = make_planner(technologies={"z": technology(), "a": technology()})
    calls = []
    marker = object()
    def research(name, path, required_recipe=None):
        calls.append((name, path, required_recipe))
        return marker
    monkeypatch.setattr(planner, "_research", research)
    path = ("item:outer", "item:widget")
    assert planner._recipe("widget", path) == (recipe, marker)
    assert calls == [("a", path, "widget")]
    assert techs.scans == 1


def test_later_lookup_observes_research_and_changed_effects(monkeypatch):
    planner, recipe, techs = make_planner(researched=["other"], technologies={"a": technology()})
    calls = []
    monkeypatch.setattr(planner, "_research", lambda name, path, required_recipe=None:
                        calls.append((name, path, required_recipe)) or name)
    assert planner._recipe("widget", ())[1] == "a"
    planner.researched.append("a")
    assert planner._recipe("widget", ()) == (recipe, None)
    techs["a"]["effects"] = []
    techs["b"] = technology()
    assert planner._recipe("widget", ())[1] == "b"
    assert calls == [("a", (), "widget"), ("b", (), "widget")]
    assert techs.scans == 3


def test_trigger_research_and_cycle_error_are_preserved():
    trigger = {"type": "craft-item", "item": {"name": "iron-plate"}, "count": 1}
    planner, _, techs = make_planner(technologies={"a": technology(trigger=trigger)})
    planner.factory["produced"]["iron-plate"] = 1
    _, plan = planner._recipe("widget", ("item:widget",))
    assert (plan.steps[0].action, plan.steps[0].effect, plan.steps[0].item) == (
        "factory_wait", "researched", "a")
    assert techs.scans == 1
    with pytest.raises(ValueError, match="Native production cycle: item:widget -> technology:a -> technology:a"):
        planner._recipe("widget", ("item:widget", "technology:a"))
    assert techs.scans == 2
