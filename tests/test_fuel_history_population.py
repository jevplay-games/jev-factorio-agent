"""FuelHistory population limits are separate from planner service-group limits."""
from copy import deepcopy

import pytest

from jev_factorio.planning.fuel_history import FuelHistory, estimated_rate
from test_fuel_history import bind
from test_grouped_fuel_service import due_scenario


def population(count):
    state, _ = due_scenario()
    bind(state)
    template = state.factory['entities']['input:drill']
    entities = {}
    for index in range(count):
        machine = deepcopy(template)
        machine['unit_number'] = index + 1
        machine['position'] = {'x': index, 'y': 0}
        machine['fuel']['coal'] = 5
        entities[f'burner:{index}'] = machine
    state.factory['entities'] = entities
    return state


def observe(state, history, tick, fuel):
    state.tick = tick
    for machine in state.factory['entities'].values():
        if machine.get('name') == 'burner-mining-drill':
            machine['fuel']['coal'] = fuel
    return history.observe(state)


def counts(summary, sampled, eligible):
    assert summary['sampled_consumers'] == sampled
    assert summary['eligible_consumers'] == eligible


def test_consumer_boundary_alias_overflow_and_cold_recovery():
    state = population(64)
    entities = state.factory['entities']
    # An identical alias remains a single unit even at the consumer limit.
    entities['alias'] = deepcopy(entities['burner:0'])
    history = FuelHistory()
    for tick, fuel, eligible in ((0, 5, 0), (300, 4, 0), (600, 3, 64)):
        counts(observe(state, history, tick, fuel), 64, eligible)
    for unit in range(1, 65):
        assert estimated_rate(state, unit) == pytest.approx(2 / 600)

    extra = deepcopy(entities['burner:0'])
    extra['unit_number'] = 65
    extra['position']['x'] = 64
    entities['burner:64'] = extra
    counts(observe(state, history, 900, 2), 0, 0)
    assert all(estimated_rate(state, unit) is None for unit in range(1, 66))

    del entities['burner:64']
    for tick, fuel, eligible in ((1200, 5, 0), (1500, 4, 0), (1800, 3, 64)):
        counts(observe(state, history, tick, fuel), 64, eligible)
        assert estimated_rate(state, 1) == (pytest.approx(2 / 600) if eligible else None)


def test_entity_row_boundary_overflow_and_cold_recovery():
    state = population(1)
    entities = state.factory['entities']
    for index in range(511):
        entities[f'irrelevant:{index}'] = {'name': 'assembling-machine-1'}
    assert len(entities) == 512
    history = FuelHistory()
    for tick, fuel, eligible in ((0, 5, 0), (300, 4, 0), (600, 3, 1)):
        counts(observe(state, history, tick, fuel), 1, eligible)
    assert estimated_rate(state, 1) == pytest.approx(2 / 600)

    entities['irrelevant:extra'] = {'name': 'assembling-machine-1'}
    assert len(entities) == 513
    counts(observe(state, history, 900, 2), 0, 0)
    assert estimated_rate(state, 1) is None
    del entities['irrelevant:extra']
    for tick, fuel, eligible in ((1200, 5, 0), (1500, 4, 0), (1800, 3, 1)):
        counts(observe(state, history, tick, fuel), 1, eligible)
        assert estimated_rate(state, 1) == (pytest.approx(2 / 600) if eligible else None)


def test_replacement_at_same_position_starts_cold_while_others_keep_rates():
    state = population(64)
    history = FuelHistory()
    for tick, fuel in ((0, 8), (300, 7), (600, 6)):
        counts(observe(state, history, tick, fuel), 64, 64 if tick == 600 else 0)
    replacement = deepcopy(state.factory['entities']['burner:0'])
    replacement['unit_number'] = 65
    state.factory['entities']['burner:0'] = replacement
    counts(observe(state, history, 900, 5), 64, 63)
    assert estimated_rate(state, 1) is None
    assert estimated_rate(state, 65) is None
    for unit in range(2, 65):
        assert estimated_rate(state, unit) == pytest.approx(3 / 900)
    counts(observe(state, history, 1200, 4), 64, 63)
    assert estimated_rate(state, 65) is None
    counts(observe(state, history, 1500, 3), 64, 64)
    assert estimated_rate(state, 65) == pytest.approx(2 / 600)
    assert estimated_rate(state, 2) == pytest.approx(5 / 1500)
