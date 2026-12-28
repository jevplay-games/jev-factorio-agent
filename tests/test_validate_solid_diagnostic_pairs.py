"""Intent diagnostics must agree internally without becoming route authority."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as solid
from solid_routes_fixtures import fixture, parameters, build, row
from test_solid_route_wire import wire


SURVEY_FAILURES = {
    "endpoint_unavailable", "aliased_identity", "mixed_source_items",
    "missing_owned_power", "obstructed_corridor", "foreign_transport",
    "incompatible_item_or_inventory", "unsupported_endpoint_or_recipe", "survey_bound",
    "qualification_failed", "no_supported_corridor", "reserved_corridor",
}
PAIRS = {"proposed": {"ready_layout"}, "committed": {"paid_or_pending_route"},
         "unavailable": SURVEY_FAILURES}


@pytest.mark.parametrize("state", sorted(PAIRS))
@pytest.mark.parametrize("reason", sorted(SURVEY_FAILURES | {"ready_layout", "paid_or_pending_route"}))
def test_state_reason_matrix(state, reason):
    snapshot = fixture()
    snapshot.factory["solid_routes"]["diagnostics"] = [
        {"intent_index": 1, "state": state, "reason": reason}]
    if reason in PAIRS[state]:
        assert solid.routes(snapshot) == snapshot.factory["solid_routes"]["routes"]
    else:
        with pytest.raises(ValueError):
            solid.routes(snapshot)


@pytest.mark.parametrize("diagnostics", [[],
    [{"intent_index": 2, "state": "proposed", "reason": "ready_layout"}],
    [{"intent_index": True, "state": "proposed", "reason": "ready_layout"}],
    [{"intent_index": 1, "state": "proposed", "reason": "unknown"}],
])
def test_empty_and_ordinal_validation(diagnostics):
    snapshot = fixture()
    snapshot.factory["solid_routes"]["diagnostics"] = diagnostics
    if not diagnostics:
        assert solid.routes(snapshot)
    else:
        with pytest.raises(ValueError):
            solid.routes(snapshot)


def test_diagnostics_do_not_authorize_or_release_route_ownership():
    snapshot = fixture()
    command = parameters(snapshot)
    build(snapshot, command)
    paid = deepcopy(row(snapshot))
    # An internally valid survey result does not override the paid route row.
    snapshot.factory["solid_routes"]["diagnostics"] = [
        {"intent_index": 1, "state": "unavailable", "reason": "endpoint_unavailable"}]
    assert solid.routes(snapshot)[paid["route"]] == paid
    assert solid.component_complete(command, snapshot)
    assert not solid.permits("factory_configure", {"role": paid["source"]["role"]}, snapshot)
    # Nor can a committed diagnostic make an otherwise invalid command payable.
    snapshot.factory["solid_routes"]["diagnostics"][0].update(state="committed", reason="paid_or_pending_route")
    snapshot.inventory["inserter"] = 0
    assert not solid.allowed(parameters(snapshot), snapshot)
    assert row(snapshot) == paid


@pytest.mark.parametrize("phase,expected,wrong", [
    ("proposal", ("proposed", "ready_layout"), "paid_or_pending_route"),
    ("paid", ("committed", "paid_or_pending_route"), "ready_layout"),
    ("unavailable", ("unavailable", "endpoint_unavailable"), "paid_or_pending_route"),
])
def test_lua_observation_pairs_and_reason_only_corruption(phase, expected, wrong):
    factory, snapshot, lua, _ = wire()
    if phase == "unavailable":
        lua.execute('campaign.entities["recipe:iron-gear-wheel"]=nil')
    factory.observe(snapshot)
    if phase == "paid":
        route = next(iter(solid.routes(snapshot).values()))
        command = {"route": route["route"], "layout": route["layout"],
                   "part": route["steps"][0]["part"], "receipt": "pair-fixture"}
        factory.execute(solid.COMMAND, command)
        factory.observe(snapshot)
        assert lua.globals().paid_calls == 1
    diagnostic = snapshot.factory["solid_routes"]["diagnostics"][0]
    assert (diagnostic["state"], diagnostic["reason"]) == expected
    solid.routes(snapshot)
    before = deepcopy(snapshot.factory["solid_routes"]["routes"])
    diagnostic["reason"] = wrong
    with pytest.raises(ValueError):
        solid.routes(snapshot)
    assert snapshot.factory["solid_routes"]["routes"] == before
