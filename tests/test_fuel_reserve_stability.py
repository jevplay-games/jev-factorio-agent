"""Exercise grouped reserve stability with observed depletion, not native burn."""
import math

import pytest

from jev_factorio.planning.fuel_history import BASIS, FuelHistory, estimated_rate
from jev_factorio.planning.fuel_service import MAX_COAL_TARGET, MAX_RESERVE
from jev_factorio.planning.input_routes import InputRoutePlanner
from jev_factorio.planning.scheduling import RAW_TICKS_PER_ITEM
from test_fuel_history import bind
from test_grouped_fuel_service import due_scenario


ROLES = ('input:drill', 'input:inserter')


def observe(state, history, tick, stocks):
    state.tick = tick
    for capability in ('input_routes', 'output_buffers'):
        state.factory[capability]['tick'] = tick
    for role, stock in zip(ROLES, stocks):
        state.factory['entities'][role]['fuel']['coal'] = stock
    history.observe(state)


def plan(state, data):
    return InputRoutePlanner(data, state, 'rocket_launch')._need('iron-plate', 10)


def assert_group(result, state):
    evidence = result.materials['fuel_service']
    assert result.steps[0].action == 'factory_gather'
    assert evidence['acquisition_performed_by_this_plan'] is True
    assert evidence['observed_tick'] == state.tick
    assert evidence['consumer_count'] == 2
    assert {row['role']: (row['fuel'], row['target'], row['deficit'])
            for row in evidence['consumers']} == {role: (1, 5, 4) for role in ROLES}
    assert evidence['combined_deficit'] == 8
    assert result.steps[0].parameters['quantity'] == evidence['acquisition_target']
    assert evidence['acquisition_target'] == 8 + evidence['reserve']
    return evidence


@pytest.mark.parametrize('offset,capacity', [(1, 50), (1, 12), (0, 50), (-1, 50)])
def test_observed_combined_rate_at_stability_boundary(offset, capacity):
    state, data = due_scenario()
    bind(state)
    state.factory['research'] = ''
    state.factory['inventory_insertable'] = {'coal': capacity}
    history = FuelHistory()
    # Each consumer loses ten coal over the same span in two positive intervals.
    # The combined rate times mining cost is 20*m/span, exactly one at 20*m.
    span = 20 * RAW_TICKS_PER_ITEM + offset
    for tick, stock in ((0, 11), (span // 2, 6), (span, 1)):
        observe(state, history, tick, (stock, stock))
    rates = [estimated_rate(state, state.factory['entities'][role]['unit_number'])
             for role in ROLES]
    assert rates == pytest.approx([10 / span, 10 / span])
    product = sum(rates) * RAW_TICKS_PER_ITEM
    if offset > 0:
        assert product < 1
    elif offset == 0:
        assert product == 1
    else:
        assert product > 1

    evidence = assert_group(plan(state, data), state)
    assert evidence['inventory_insertable'] == capacity
    assert evidence['max_reserve'] == MAX_RESERVE
    assert evidence['max_target'] == MAX_COAL_TARGET
    if offset <= 0:
        assert evidence['reserve_basis'] == 'unstable_lead_model_combined_due_deficits_only'
        assert evidence['reserve'] == 0
        assert evidence['acquisition_target'] == 8
    else:
        assert evidence['reserve_basis'] == BASIS + '_with_bounded_estimated_service_lead'
        reserve = evidence['reserve']
        # Reported lead includes mining the final reserve; recover the base lead.
        base_lead = evidence['lead_ticks_estimate'] - reserve * RAW_TICKS_PER_ITEM
        expected = min(MAX_RESERVE, MAX_COAL_TARGET - 8, capacity - 8,
                       math.ceil(sum(rates) * base_lead / (1 - product)))
        assert reserve == expected > 0
        assert reserve <= MAX_RESERVE
        assert 8 + reserve <= min(MAX_COAL_TARGET, capacity)


def test_incomplete_consumer_history_blocks_reserve_until_later_recovery():
    state, data = due_scenario()
    bind(state)
    state.factory['research'] = ''
    state.factory['inventory_insertable'] = {'coal': 12}
    history = FuelHistory()
    for tick, stocks in ((0, (3, 2)), (300, (2, 2)), (600, (1, 1))):
        observe(state, history, tick, stocks)
    units = [state.factory['entities'][role]['unit_number'] for role in ROLES]
    assert estimated_rate(state, units[0]) == pytest.approx(2 / 600)
    assert estimated_rate(state, units[1]) is None
    evidence = assert_group(plan(state, data), state)
    assert evidence['reserve_basis'] == 'unknown_burn_rate_combined_due_deficits_only'
    assert evidence['reserve'] == 0
    assert evidence['acquisition_target'] == 8

    # A refill starts a fresh window; two later drops restore the estimate.
    for tick, stocks in ((900, (1, 3)), (1200, (1, 2)), (1500, (1, 1))):
        observe(state, history, tick, stocks)
    assert estimated_rate(state, units[0]) == pytest.approx(2 / 1500)
    assert estimated_rate(state, units[1]) == pytest.approx(2 / 600)
    evidence = assert_group(plan(state, data), state)
    assert evidence['reserve_basis'] == BASIS + '_with_bounded_estimated_service_lead'
    assert 0 < evidence['reserve'] <= min(MAX_RESERVE, MAX_COAL_TARGET - 8, 4)
