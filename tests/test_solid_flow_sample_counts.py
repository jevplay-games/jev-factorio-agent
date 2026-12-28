from copy import deepcopy

import pytest

from coal_supply_fixtures import full as coal_full
from jev_factorio import solid_routes
from solid_routes_fixtures import ROUTE, commission, fixture, full, row


def ready(method):
    state = fixture()
    full(state)
    commission(state)
    route = row(state)
    if method == "exclusive_fuel_lower_bound":
        route["item"] = "coal"
        route["target"].update(name="stone-furnace", inventory="fuel", recipe="")
        state.factory["entities"][route["target"]["role"]].update(name="stone-furnace", recipe="")
        route["flow"]["method"] = method
    return state


@pytest.mark.parametrize("method", ["stoichiometric_balance", "exclusive_fuel_lower_bound"])
@pytest.mark.parametrize("first,last_positive,received,samples,valid", [
    (100, 100, 3, 3, False),  # baseline is not a positive observation
    (100, 102, 3, 3, False),  # at most one positive update per later tick
    (100, 103, 2, 3, False),  # repeated observations cannot create deliveries
    (100, 103, 3, 3, True),   # exact minimum at three distinct ticks
    (100, 101, 20, 1, True),  # one large delivery is one positive sample
    (100, 100, 0, 0, True),   # empty baseline
    (100, 103, 0, 0, False),  # no positive sample can advance its timestamp
    (101, 103, 3, 3, False),  # first tick independently limits the count
])
def test_ordinary_sample_bounds(method, first, last_positive, received, samples, valid):
    state = ready(method)
    flow = row(state)["flow"]
    flow.update(first_tick=first, last_positive_tick=last_positive,
                received=received, sent=max(received, 3), positive_samples=samples)
    before = deepcopy(state.factory)
    if valid:
        solid_routes.validate_row(row(state), ROUTE)
    else:
        with pytest.raises(ValueError):
            solid_routes.validate_row(row(state), ROUTE)
        assert not solid_routes.flow_complete(ROUTE, row(state)["layout"], state)
    assert state.factory == before


def test_exact_flow_threshold_and_single_large_delivery():
    state = ready("stoichiometric_balance")
    flow = row(state)["flow"]
    flow.update(first_tick=state.tick-120, last_positive_tick=state.tick-117,
                positive_samples=3, received=3, sent=3)
    assert solid_routes.flow_complete(ROUTE, row(state)["layout"], state)
    flow.update(positive_samples=1, received=20, sent=20)
    assert not solid_routes.flow_complete(ROUTE, row(state)["layout"], state)


def test_mined_coal_allows_first_positive_at_baseline():
    state = coal_full()
    source = state.factory["coal_supply"]["sources"]["alpha"]
    route = state.factory["solid_routes"]["routes"][source["route"]]
    flow = route["flow"]
    flow.update(first_tick=100, last_positive_tick=102, positive_samples=3, received=3, sent=3)
    solid_routes.validate_row(route, source["route"])
    flow["positive_samples"] = 4
    with pytest.raises(ValueError):
        solid_routes.validate_row(route, source["route"])


def test_mined_coal_live_fixture_remains_valid():
    state = coal_full()
    routes = solid_routes.routes(state)
    assert routes
    assert all(solid_routes.flow_complete(key, value["layout"], state) for key, value in routes.items())
