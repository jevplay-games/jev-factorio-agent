from copy import deepcopy

import pytest

from jev_factorio import input_routes as routes
from input_routes_fixtures import SOURCE, LAYOUT, fixture, full, commission, row


OTHER = "recipe:copper-plate"


def pair():
    state = full(fixture())
    commission(state)
    first = row(state)
    second = deepcopy(first)
    second.update(source=OTHER, source_unit=217, item="copper-plate", ore="copper-ore",
                  layout="input:217:1")
    second["flow"].update(layout=second["layout"], source_unit=217)
    entities = state.factory["entities"]
    entities[OTHER] = deepcopy(entities[SOURCE])
    entities[OTHER]["unit_number"] = 217
    for part in second["parts"].values():
        old_role = part["role"]
        part.update(role="copper:" + old_role, receipt="copper:" + part["receipt"],
                    unit_number=part["unit_number"] + 200)
        entities[part["role"]] = deepcopy(entities[old_role])
        entities[part["role"]]["unit_number"] = part["unit_number"]
    state.factory["input_routes"]["sources"][OTHER] = second
    return state


def component(row):
    paid = row["parts"]["drill"]
    return dict(source=row["source"], layout=row["layout"], part="drill",
                receipt=paid["receipt"], reserve_belts=row["reserve_belts"])


def service(row):
    return {"role": row["parts"]["drill"]["role"], "item": "coal"}


def test_disjoint_routes_allow_service_and_completion():
    state = pair()
    for route in routes.sources(state).values():
        assert routes.permits("factory_insert", service(route), state)
        assert routes.component_complete(component(route), state)
        assert routes.flow_complete(route["source"], route["layout"], state)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("collision", ["role", "drill_unit", "source_unit",
                                       "part_to_source", "source_to_part"])
def test_cross_route_aliases_reject_service_and_completion(collision, reverse):
    state = pair()
    rows = state.factory["input_routes"]["sources"]
    a, b = rows[SOURCE], rows[OTHER]
    if collision == "role":
        b["parts"]["drill"][collision] = a["parts"]["drill"][collision]
    elif collision == "drill_unit":
        b["parts"]["drill"]["unit_number"] = a["parts"]["drill"]["unit_number"]
    elif collision == "source_unit":
        b["source_unit"] = a["source_unit"]
    elif collision == "part_to_source":
        b["parts"]["drill"]["unit_number"] = a["source_unit"]
    else:
        b["source_unit"] = a["parts"]["drill"]["unit_number"]
    if reverse:
        state.factory["input_routes"]["sources"] = dict(reversed(list(rows.items())))
    before = deepcopy(state)
    with pytest.raises(ValueError):
        routes.sources(state)
    with pytest.raises(ValueError):
        routes.permits("factory_insert", service(a), state)
    for route in (a, b):
        assert not routes.component_complete(component(route), state)
        assert not routes.flow_complete(route["source"], route["layout"], state)
    assert state == before


@pytest.mark.parametrize("bad_unit", [True, 104.0])
def test_live_component_identity_requires_an_integer(bad_unit):
    state = pair()
    first = row(state)
    paid = first["parts"]["drill"]
    # Match a numeric paid unit exactly under Python's loose equality.
    paid["unit_number"] = 1 if bad_unit is True else 104
    state.factory["entities"][paid["role"]]["unit_number"] = bad_unit
    before = deepcopy(state)
    assert not routes.current(first, state)
    assert not routes.permits("factory_insert", service(first), state)
    assert not routes.component_complete(component(first), state)
    assert not routes.flow_complete(SOURCE, LAYOUT, state)
    assert state == before


def test_partially_paid_route_keeps_disjoint_ownership_and_construction():
    state = pair()
    second = state.factory["input_routes"]["sources"][OTHER]
    for name in list(second["parts"])[1:]:
        del second["parts"][name]
    second.update(state="building", topology=False, flow={})
    state.inventory.update({"transport-belt": 23, "burner-mining-drill": 1})
    next_step = second["steps"][1]
    request = dict(source=OTHER, layout=second["layout"], part=next_step["part"],
                   receipt="new-receipt", reserve_belts=second["reserve_belts"])
    assert routes.allowed(request, state)
    assert routes.permits("factory_insert", service(row(state)), state)
    assert not routes.flow_complete(OTHER, second["layout"], state)
    second["parts"]["inserter"]["receipt"] = row(state)["parts"]["drill"]["receipt"]
    assert routes.allowed(request, state)
    assert routes.flow_complete(SOURCE, LAYOUT, state)


@pytest.mark.parametrize("reverse", [False, True])
def test_legacy_cross_route_receipts_preserve_service_and_completion(reverse):
    state = pair()
    rows = state.factory["input_routes"]["sources"]
    a, b = rows[SOURCE], rows[OTHER]
    b["parts"]["drill"]["receipt"] = a["parts"]["drill"]["receipt"]
    if reverse:
        state.factory["input_routes"]["sources"] = dict(reversed(list(rows.items())))
    before = deepcopy(state)
    for route in (a, b):
        assert routes.permits("factory_insert", service(route), state)
        assert routes.component_complete(component(route), state)
        assert routes.flow_complete(route["source"], route["layout"], state)
    assert state == before


@pytest.mark.parametrize("owner", [SOURCE, OTHER])
def test_new_build_rejects_receipt_used_by_any_route(owner):
    state = pair()
    rows = state.factory["input_routes"]["sources"]
    target = rows[OTHER]
    for name in list(target["parts"])[1:]:
        del target["parts"][name]
    target.update(state="building", topology=False, flow={})
    state.inventory.update({"transport-belt": 23, "burner-mining-drill": 1})
    request = dict(source=OTHER, layout=target["layout"], part=target["steps"][1]["part"],
                   receipt=rows[owner]["parts"]["inserter"]["receipt"], reserve_belts=20)
    assert not routes.allowed(request, state)
    request["receipt"] = "fresh-receipt"
    assert routes.allowed(request, state)
