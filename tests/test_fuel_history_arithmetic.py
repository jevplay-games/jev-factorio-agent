"""Extreme numeric evidence must not escape observation or fund reserves."""
import pytest

from jev_factorio.planning.fuel_history import BASIS, FuelHistory, estimated_rate
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_boiler_fuel_service import boiler_state
from test_fuel_history import bind
from test_fuel_service_bounds import direct
from test_grouped_fuel_service import due_scenario


HUGE = 10 ** 400


@pytest.fixture(params=['input:inserter', 'utility:boiler'])
def setup_consumer(request):
    role = request.param
    state, data = boiler_state() if role == 'utility:boiler' else due_scenario()
    bind(state)
    state.factory['research'] = ''
    state.factory['inventory_insertable'] = {'coal': 50}
    # For the route plan, avoid another consumer requiring a rate.
    if role == 'input:inserter':
        state.factory['entities']['input:drill']['fuel']['coal'] = 5
    return state, data, role, FuelHistory()


def observe(state, role, history, tick, stock):
    state.tick = tick
    for capability in ('input_routes', 'output_buffers'):
        state.factory[capability]['tick'] = tick
    state.factory['entities'][role]['fuel']['coal'] = stock
    return history.observe(state)


def rate(state, role):
    return estimated_rate(state, state.factory['entities'][role]['unit_number'])


def reserve(state, data, role):
    plan = (ReadyWorkPlanner(data, state, 'rocket_launch')._fuel(role, ())
            if role == 'utility:boiler' else direct(state, data))
    return plan.materials['fuel_service']['reserve']


def test_skipped_positive_drop_keeps_accepted_window_rate(setup_consumer):
    state, data, role, history = setup_consumer
    for tick, stock in ((0, 6), (300, 5), (600, 4)):
        observe(state, role, history, tick, stock)
    assert rate(state, role) == pytest.approx(2 / 600)
    observe(state, role, history, 660, 1)
    assert rate(state, role) == pytest.approx(2 / 600)
    assert reserve(state, data, role) > 0


@pytest.mark.parametrize('coordinate', ['x', 'y'])
@pytest.mark.parametrize('value', [HUGE, -HUGE])
def test_unrepresentable_coordinate_resets_history_and_clean_samples_recover(setup_consumer, coordinate, value):
    state, data, role, history = setup_consumer
    for tick, stock in ((0, 3), (300, 2), (600, 1)):
        observe(state, role, history, tick, stock)
    assert rate(state, role) == pytest.approx(2 / 600)
    machine = state.factory['entities'][role]
    old = machine['position'][coordinate]
    machine['position'][coordinate] = value
    assert observe(state, role, history, 900, 1)['eligible_consumers'] == 0
    assert rate(state, role) is None
    machine['position'][coordinate] = old
    assert reserve(state, data, role) == 0
    for tick, stock in ((1200, 3), (1500, 2), (1800, 1)):
        summary = observe(state, role, history, tick, stock)
    assert summary['eligible_consumers'] >= 1
    assert rate(state, role) == pytest.approx(2 / 600)
    assert reserve(state, data, role) > 0


@pytest.mark.parametrize('initial', [HUGE, 10000])
def test_unusable_depletion_is_not_eligible_and_recovers(setup_consumer, initial):
    state, data, role, history = setup_consumer
    for tick, stock in ((0, initial), (300, initial - 1), (600, 1)):
        summary = observe(state, role, history, tick, stock)
    assert summary['eligible_consumers'] == 0
    assert rate(state, role) is None
    assert reserve(state, data, role) == 0
    for tick, stock in ((900, 3), (1200, 2), (1500, 1)):
        summary = observe(state, role, history, tick, stock)
    assert summary['eligible_consumers'] >= 1
    assert rate(state, role) == pytest.approx(2 / 600)
    assert state._fuel_service_history['basis'] == BASIS
    assert reserve(state, data, role) > 0


@pytest.mark.parametrize('invalid', [HUGE, -HUGE, float('inf'), float('nan'), True, '1'])
def test_supplied_malformed_rate_is_not_used(setup_consumer, invalid):
    state, data, role, history = setup_consumer
    for tick, stock in ((0, 3), (300, 2), (600, 1)):
        observe(state, role, history, tick, stock)
    unit = state.factory['entities'][role]['unit_number']
    state._fuel_service_history['rates'][unit]['rate_per_tick'] = invalid
    assert rate(state, role) is None
    assert reserve(state, data, role) == 0
    observe(state, role, history, 900, 1)
    assert rate(state, role) == pytest.approx(2 / 900)
    assert reserve(state, data, role) > 0


def test_recovered_rate_remains_bound_to_current_consumer(setup_consumer):
    state, data, role, history = setup_consumer
    for tick, stock in ((0, HUGE), (300, HUGE - 1), (600, 1)):
        summary = observe(state, role, history, tick, stock)
    assert summary['eligible_consumers'] == 0
    for tick, stock in ((900, 3), (1200, 2), (1500, 1)):
        summary = observe(state, role, history, tick, stock)
    assert summary['eligible_consumers'] >= 1
    assert rate(state, role) == pytest.approx(2 / 600)
    assert reserve(state, data, role) > 0
    state.factory['entities'][role]['fuel']['coal'] = 0
    assert rate(state, role) is None
    assert reserve(state, data, role) == 0
