"""Refills between spaced samples invalidate only the affected consumer."""
import pytest

from jev_factorio.planning.fuel_history import FuelHistory, estimated_rate, MAX_SAMPLES
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_boiler_fuel_service import boiler_state
from test_fuel_history import bind, unit
from test_grouped_fuel_service import due_scenario


def observe(state, history, tick, readings):
    state.tick = tick
    for role, fuel in readings.items():
        state.factory['entities'][role]['fuel']['coal'] = fuel
    history.observe(state)


def test_intervening_refill_requires_fresh_evidence_and_keeps_other_consumer():
    state, _ = due_scenario()
    bind(state)
    history = FuelHistory()
    drill, inserter = 'input:drill', 'input:inserter'
    other = state.factory['entities'][inserter]['unit_number']
    for tick, fuel in ((0, 5), (300, 4), (600, 3)):
        observe(state, history, tick, {drill: fuel, inserter: fuel})
    assert estimated_rate(state, unit(state)) == pytest.approx(2 / 600)
    observe(state, history, 610, {drill: 2})
    assert estimated_rate(state, unit(state)) == pytest.approx(2 / 600)
    observe(state, history, 620, {drill: 3})
    assert estimated_rate(state, unit(state)) is None
    assert estimated_rate(state, other) == pytest.approx(2 / 600)
    observe(state, history, 920, {drill: 2})
    assert estimated_rate(state, unit(state)) is None
    observe(state, history, 1220, {drill: 1})
    assert estimated_rate(state, unit(state)) == pytest.approx(2 / 600)


@pytest.mark.parametrize('first,second', [(2, 3), (3, 2)])
def test_conflicting_readings_at_same_intervening_tick_reset(first, second):
    state, _ = due_scenario()
    bind(state)
    history = FuelHistory()
    role = 'input:drill'
    for tick, fuel in ((0, 5), (300, 4), (600, 3), (610, first), (610, second)):
        observe(state, history, tick, {role: fuel})
    assert estimated_rate(state, unit(state)) is None


def test_fast_polling_preserves_spaced_sampling_and_clear():
    state, _ = due_scenario()
    bind(state)
    history = FuelHistory()
    role = 'input:drill'
    for tick in range(0, 601, 10):
        observe(state, history, tick, {role: 5 - tick // 300})
    assert estimated_rate(state, unit(state)) == pytest.approx(2 / 600)
    assert len(history._samples[unit(state)][1]) <= MAX_SAMPLES
    assert set(history._observations) == set(history._samples)
    history.clear()
    assert not history._samples and not history._observations
    observe(state, history, 610, {role: 3})
    assert estimated_rate(state, unit(state)) is None


def test_boiler_plan_discards_stale_reserve_after_intervening_refill():
    state, data = boiler_state()
    state.factory['research'] = ''
    history = FuelHistory()
    role = 'utility:boiler'
    for tick, fuel in ((0, 5), (300, 4), (600, 3)):
        observe(state, history, tick, {role: fuel})
    before = ReadyWorkPlanner(data, state, 'rocket_launch')._fuel(role, ())
    assert before.materials['fuel_service']['reserve'] > 0
    observe(state, history, 610, {role: 2})
    observe(state, history, 620, {role: 3})
    after = ReadyWorkPlanner(data, state, 'rocket_launch')._fuel(role, ())
    assert after.materials['fuel_service']['reserve'] == 0
