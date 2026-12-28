"""A bounded depletion window can age out while observations continue."""
import pytest

from jev_factorio.planning.fuel_history import (
    BASIS, FuelHistory, MAX_SAMPLES, MIN_SAMPLE_TICKS, MIN_SPAN_TICKS,
    estimated_rate,
)
from jev_factorio.planning.fuel_service import service_plan
from jev_factorio.planning.input_routes import InputRoutePlanner
from test_boiler_fuel_service import boiler_state


ROLES = ('utility:boiler', 'input:inserter')


def test_flat_consumer_ages_out_then_recovers_grouped_reserve():
    state, data = boiler_state()
    state.factory['entities']['input:drill']['fuel']['coal'] = 5
    state.factory['research'] = ''
    state.factory['inventory_insertable'] = {'coal': 50}
    history = FuelHistory()
    units = [state.factory['entities'][role]['unit_number'] for role in ROLES]
    spacing = MIN_SAMPLE_TICKS

    def poll(tick, boiler):
        # The other consumer keeps losing stock, with enough positive fuel to
        # remain eligible through the entire retained window.
        inserter = max(1, 7 - tick // (2 * spacing))
        state.tick = tick
        for capability in ('input_routes', 'output_buffers'):
            state.factory[capability]['tick'] = tick
        for role, stock in zip(ROLES, (boiler, inserter)):
            state.factory['entities'][role]['fuel']['coal'] = stock
        history.observe(state)

    def check_group(reserve_expected):
        planner = InputRoutePlanner(data, state, 'rocket_launch')
        result = service_plan(planner, ROLES[0], 'recipe:iron-plate', (), planner._acquire)
        evidence = result.materials['fuel_service']
        assert result.steps[0].action == 'factory_gather'
        assert evidence['consumer_count'] == 2
        deficits = {row['role']: row['deficit'] for row in evidence['consumers']}
        assert deficits == {role: 5 - state.factory['entities'][role]['fuel']['coal']
                            for role in ROLES}
        assert evidence['combined_deficit'] == sum(deficits.values())
        assert evidence['acquisition_target'] == sum(deficits.values()) + evidence['reserve']
        assert result.steps[0].parameters['quantity'] == evidence['acquisition_target']
        if reserve_expected:
            assert evidence['reserve'] > 0
            assert evidence['reserve_basis'] == BASIS + '_with_bounded_estimated_service_lead'
        else:
            assert evidence['reserve'] == 0
            assert evidence['reserve_basis'] == 'unknown_burn_rate_combined_due_deficits_only'

    # Two drops establish the rate; subsequent flat readings retain them until
    # the oldest sample is pushed out of the 17-sample window.
    for index in range(MAX_SAMPLES):
        poll(index * spacing, max(3, 5 - index))
    assert estimated_rate(state, units[0]) == pytest.approx(2 / ((MAX_SAMPLES - 1) * spacing))
    assert estimated_rate(state, units[1]) == pytest.approx(6 / ((MAX_SAMPLES - 1) * spacing))
    check_group(True)

    samples = list(history._samples[units[0]][1])
    for offset in (1, spacing // 2, spacing - 1):
        poll((MAX_SAMPLES - 1) * spacing + offset, 3)
        assert list(history._samples[units[0]][1]) == samples
        assert estimated_rate(state, units[0]) == pytest.approx(2 / ((MAX_SAMPLES - 1) * spacing))
        assert estimated_rate(state, units[1]) == pytest.approx(6 / ((MAX_SAMPLES - 1) * spacing))
    check_group(True)

    poll(MAX_SAMPLES * spacing, 3)
    samples = list(history._samples[units[0]][1])
    assert samples[0] == (spacing, 4)
    assert samples[-1][0] - samples[0][0] >= MIN_SPAN_TICKS
    assert estimated_rate(state, units[0]) is None
    assert estimated_rate(state, units[1]) == pytest.approx(6 / ((MAX_SAMPLES - 1) * spacing))
    check_group(False)

    # Once the second old drop has also aged out, one fresh drop is still
    # insufficient; the second fresh drop makes the rate eligible again.
    poll((MAX_SAMPLES + 1) * spacing, 2)
    assert estimated_rate(state, units[0]) is None
    assert estimated_rate(state, units[1]) == pytest.approx(5 / ((MAX_SAMPLES - 1) * spacing))
    check_group(False)
    poll((MAX_SAMPLES + 2) * spacing, 1)
    assert estimated_rate(state, units[0]) == pytest.approx(2 / ((MAX_SAMPLES - 1) * spacing))
    assert estimated_rate(state, units[1]) == pytest.approx(5 / ((MAX_SAMPLES - 1) * spacing))
    check_group(True)
