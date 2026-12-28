"""Validate producer energy evidence from the real Lua extension API double."""
from copy import deepcopy
import math

import pytest

from coal_supply_fixtures import full, snapshot
from test_coal_supply_lua import runtime
from jev_factorio import coal_supply


def row_of(state, target="alpha"):
    return state.factory["coal_supply"]["sources"][target]


def test_lua_branches_qualify_and_zero_burn_is_valid():
    state = full()
    assert coal_supply.flow_complete(state)
    for target in ("alpha", "beta"):
        coal_supply.validate_row(row_of(state, target), target)
    lua = runtime()
    lua.execute('coal_all()')
    state = snapshot(lua)
    assert row_of(state)["flow"]["burned_lower_joules"] == 0
    coal_supply.validate_row(row_of(state), "alpha")
    assert not coal_supply.flow_complete(state)


@pytest.mark.parametrize("field,change", [
    ("burned_lower_joules", 1_000_000),
    ("initial_fuel_joules", 1_000_000),
    ("target_fuel_joules", 1_000_000),
    ("fuel_value_joules", 1_000_000),
    ("manual_inserted", 1),
    ("delivered_lower", -1),
])
def test_each_altered_energy_input_invalidates_row_and_network(field, change):
    state = full()
    row = row_of(state)
    row["flow"][field] += change
    with pytest.raises(ValueError, match="Invalid coal source/consumer lower-bound evidence"):
        coal_supply.validate_row(row, "alpha")
    assert not coal_supply.flow_complete(state)


def test_fabricated_burn_below_old_upper_bound_cannot_qualify():
    state = full()
    flow = row_of(state)["flow"]
    flow["target_fuel_joules"] = (flow["initial_fuel_joules"]
        + (flow["delivered_lower"] + flow["manual_inserted"]) * flow["fuel_value_joules"])
    flow["burned_lower_joules"] = 1
    assert flow["burned_lower_joules"] < (flow["initial_fuel_joules"]
        + (flow["mined"] + flow["manual_inserted"]) * flow["fuel_value_joules"])
    with pytest.raises(ValueError, match="Invalid coal source/consumer lower-bound evidence"):
        coal_supply.validate_row(row_of(state), "alpha")
    assert not coal_supply.flow_complete(state)


def test_lua_manual_topup_included_in_balance():
    lua = runtime()
    lua.execute('coal_all();campaign.transfer("alpha","coal",3,"manual:balance",false);'
                'coal_pulse();coal_pulse();coal_pulse()')
    state = snapshot(lua)
    assert row_of(state)["flow"]["manual_inserted"] == 3
    assert coal_supply.flow_complete(state)
    altered = deepcopy(row_of(state))
    altered["flow"]["manual_inserted"] = 0
    with pytest.raises(ValueError, match="Invalid coal source/consumer lower-bound evidence"):
        coal_supply.validate_row(altered, "alpha")


@pytest.mark.parametrize("field", sorted(coal_supply.FLOW_NUMBERS))
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 10**400])
def test_nonfinite_or_unrepresentable_energy_rejected(field, value):
    row = row_of(full())
    row["flow"][field] = value
    with pytest.raises(ValueError, match="Invalid coal source/consumer lower-bound evidence"):
        coal_supply.validate_row(row, "alpha")


def test_native_rounding_tolerance_accepts_one_ulp():
    row = row_of(full())
    flow = row["flow"]
    flow["burned_lower_joules"] = math.nextafter(flow["burned_lower_joules"], math.inf)
    coal_supply.validate_row(row, "alpha")


def test_zero_balance_cannot_certify_even_tiny_positive_burn_at_large_scale():
    row = row_of(full())
    flow = row["flow"]
    flow.update(initial_fuel_joules=2**52, target_fuel_joules=2**52,
                fuel_value_joules=1, burned_lower_joules=0.25)
    flow["target_fuel_joules"] += flow["delivered_lower"]
    with pytest.raises(ValueError, match="Invalid coal source/consumer lower-bound evidence"):
        coal_supply.validate_row(row, "alpha")


def test_difference_beyond_rounding_tolerance_is_rejected():
    row = row_of(full())
    row["flow"]["burned_lower_joules"] += 100
    with pytest.raises(ValueError, match="Invalid coal source/consumer lower-bound evidence"):
        coal_supply.validate_row(row, "alpha")
