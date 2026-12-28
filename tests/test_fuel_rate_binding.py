"""Same-tick snapshots must still match the facts behind a depletion rate."""
from copy import deepcopy

import pytest

from jev_factorio.planning.fuel_history import estimated_rate, MAX_CONSUMERS, MAX_ENTITIES
from test_fuel_history import measured_state, unit
from test_fuel_service_bounds import direct


@pytest.mark.parametrize('change', ['position', 'type', 'removed', 'unit', 'refill',
                                    'depletion', 'bad_fuel', 'alias_stock', 'alias_type'])
def test_unobserved_changes_invalidate_rate(change):
    state, _, _ = measured_state()
    original_unit = unit(state)
    state = deepcopy(state)
    entities = state.factory['entities']
    machine = entities['input:drill']
    if change == 'position':
        machine['position']['x'] += 1
    elif change == 'type':
        machine['name'] = 'burner-inserter'
    elif change == 'removed':
        del entities['input:drill']
    elif change == 'unit':
        machine['unit_number'] += 10000
    elif change == 'refill':
        machine['fuel']['coal'] += 1
    elif change == 'depletion':
        machine['fuel']['coal'] = 0
    elif change == 'bad_fuel':
        machine['fuel']['coal'] = True
    else:
        entities['alias'] = deepcopy(machine)
        if change == 'alias_stock':
            entities['alias']['fuel']['coal'] += 1
        else:
            entities['alias']['name'] = 'assembling-machine-1'
    assert estimated_rate(state, original_unit) is None


def test_copy_consistent_alias_and_fresh_observation_keep_rate():
    state, _, history = measured_state()
    copied = deepcopy(state)
    copied.factory['entities']['alias'] = deepcopy(copied.factory['entities']['input:drill'])
    assert estimated_rate(copied, unit(copied)) == pytest.approx(2 / 600)
    state.tick += 300
    state.factory['entities']['input:drill']['fuel']['coal'] = 1
    history.observe(state)
    assert estimated_rate(state, unit(state)) == pytest.approx(2 / 900)


@pytest.mark.parametrize('limit', ['entities', 'consumers'])
def test_use_rechecks_limits(limit):
    state, _, _ = measured_state()
    entities = state.factory['entities']
    if limit == 'entities':
        for i in range(MAX_ENTITIES):
            entities[f'extra:{i}'] = {}
    else:
        for i in range(MAX_CONSUMERS):
            entities[f'extra:{i}'] = dict(name='burner-inserter', unit_number=100000+i,
                fuel={'coal': 1}, position={'x': i, 'y': 0})
    assert estimated_rate(state, unit(state)) is None


def test_stale_stock_evidence_cannot_increase_real_planner_acquisition():
    state, data, _ = measured_state()
    state.factory['research'] = ''
    before = direct(state, data)
    assert before.materials['fuel_service']['reserve'] > 0
    changed = deepcopy(state)
    changed.factory['entities']['input:drill']['fuel']['coal'] = 0
    stale = direct(changed, data)
    without = deepcopy(changed)
    without._fuel_service_history = {}
    baseline = direct(without, data)
    assert stale.materials['fuel_service']['reserve'] == 0
    assert stale.steps[0].parameters['quantity'] == baseline.steps[0].parameters['quantity']
    assert stale.steps[0].parameters['quantity'] < before.steps[0].parameters['quantity']


@pytest.mark.parametrize('alias', [False, True])
def test_oversized_coordinate_discards_history(alias):
    state, data, history = measured_state()
    state.factory['research'] = ''
    entities = state.factory['entities']
    machine = entities['input:drill']
    if alias:
        assert direct(state, data).materials['fuel_service']['reserve'] > 0
        machine = entities['alias'] = deepcopy(machine)
        machine['name'] = 'assembling-machine-1'
    machine['position']['x'] = 10**400

    assert estimated_rate(state, unit(state)) is None
    if alias:
        plan = direct(state, data)
        service = plan.materials['fuel_service']
        assert service['reserve'] == 0
        assert plan.steps[0].parameters['quantity'] == service['combined_deficit']
    assert history.observe(state)['sampled_consumers'] == 0


def test_oversized_attached_rate_is_rejected():
    state, _, _ = measured_state()
    state._fuel_service_history['rates'][unit(state)]['rate_per_tick'] = 10**400
    assert estimated_rate(state, unit(state)) is None
