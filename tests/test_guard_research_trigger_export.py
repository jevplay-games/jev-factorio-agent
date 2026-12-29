"""Exercise the shipped exporter against variant-specific Lua trigger objects."""
import copy

import pytest

from factorio_runtime_mock import run
from jev_factorio import research_catalog as rc
from test_research_catalog import DATA_20


@pytest.mark.parametrize("missing", [("type",), ("item",), ("entity",), ("fluid",), ("count",),
                                     ("entity", "fluid"),
                                     ("type", "entity", "fluid", "count"),
                                     ("type", "item", "fluid", "count"),
                                     ("type", "item", "entity", "count")])
def test_trigger_members_can_raise_without_aborting_export(missing):
    data = copy.deepcopy(DATA_20)
    data["technology"]["electronics"]["research_trigger"] = {
        "type": "craft-item", "item": "copper-cable", "entity": "assembling-machine-1",
        "fluid": "water", "count": 10,
    }
    # A proxy makes every write fail, and missing members raise as on LuaObjects.
    # Mix prototype objects and strings to exercise both normalization paths.
    setup = '''
    do
        local tech = prototypes.technology["electronics"]
        local values = tech.research_trigger
        values.item = {name = values.item}
        values.fluid = {name = values.fluid}
        for _, key in ipairs(MISSING) do values[key] = nil end
        rawset(tech, "research_trigger", setmetatable({}, {
            __index = function(_, key)
                if values[key] == nil then error("unavailable " .. key) end
                return values[key]
            end,
            __newindex = function() error("trigger is read-only") end
        }))
    end
    '''.replace("MISSING", "{" + ", ".join('"' + key + '"' for key in missing) + "}")
    raw = run(setup + rc.lua_source(), data, api="2.0", mods={"base": "2.0.77"})
    assert raw["schema"] == rc.SCHEMA
    expected = {"type": "craft-item", "item": "copper-cable", "entity": "assembling-machine-1",
                "fluid": "water", "count": 10}
    for key in missing:
        del expected[key]
    assert raw["technologies"]["electronics"]["trigger"] == expected
    catalog = rc.parse(raw)
    assert catalog["technologies"]["electronics"]["trigger"] == expected
    assert catalog["technologies"]["automation"]["trigger"] is None
    tree = rc.Tree(catalog)
    current = tree.summary(set(), None, None, {})["current"]
    if "type" in missing:
        assert current is None
        current = tree.summary(set(), "electronics", None, {})["current"]
    assert current is not None
    assert current["name"] == "electronics"
    assert current["on_path"] is True
    assert current["trigger"] == expected
    assert current["progress"] is None
    ordinary = tree.summary(set(), "automation", 0.5, {})["current"]
    assert ordinary is not None
    assert ordinary["name"] == "automation"
    assert ordinary["trigger"] is None
    assert ordinary["progress"] == 0.5
