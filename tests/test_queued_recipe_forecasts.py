"""Malformed queued recipes must not fabricate material or release pledges."""
from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger, uncommitted_input
from jev_factorio.planning.materials import requirements
from test_factory import catalog, machine, snapshot


@pytest.mark.parametrize('field,value', [
    ('probability', True), ('probability', float('nan')),
    ('product', True), ('product', 0), ('product', float('nan')),
    ('product', 10**1000), ('ingredient', True), ('ingredient', 0),
    ('ingredient', float('nan')), ('ingredient', 10**1000),
    ('ingredient', 1e-320), ('product', 1e308),
])
def test_bad_arithmetic_is_unsupported_or_rejected_consistently(field, value):
    data = catalog()
    recipe = data.recipes['iron-plate']
    if field == 'probability':
        recipe['products'][0]['probability'] = value
    else:
        recipe['products' if field == 'product' else 'ingredients'][0]['amount'] = value
    state = snapshot(inventory={})
    target = machine(recipe='iron-plate', input={'iron-ore': 10}, crafting=True)
    state.factory['entities']['furnace'] = target
    before = deepcopy(state)
    try:
        ledger = SupplyLedger.capture(state, data)
    except ValueError:
        with pytest.raises(ValueError):
            uncommitted_input(target, data, 'iron-ore', require_supported=True)
    else:
        assert not ledger.queued_output and not ledger.in_flight_output
        assert ledger.carried == {}
        assert requirements({'iron-plate': 1}, ledger.forecast_stock(), []).shortages == {'iron-plate': 1}
        with pytest.raises(ValueError):
            uncommitted_input(target, data, 'iron-ore', require_supported=True)
    assert state == before


def test_in_flight_plus_queued_output_overflow_rejected_by_both_paths():
    data = catalog()
    data.recipes['iron-plate']['products'][0]['amount'] = 1e308
    state = snapshot(inventory={})
    target = machine(recipe='iron-plate', input={'iron-ore': 1}, crafting=True)
    state.factory['entities']['furnace'] = target
    with pytest.raises(ValueError):
        SupplyLedger.capture(state, data)
    with pytest.raises(ValueError):
        uncommitted_input(target, data, 'iron-ore', require_supported=True)


@pytest.mark.parametrize('entry_point', ['ledger', 'input'])
@pytest.mark.parametrize('required,stock,output', [
    (2**53 + 1, 2**53, 1),  # Rounding the requirement down would fund a missing batch.
    (2**53 + 4, 2**53 + 3, 1),  # Stock can also round up.
    (1, 1, 2**53 + 1),
])
def test_lossy_integer_quantities_rejected(entry_point, required, stock, output):
    data = catalog()
    recipe = data.recipes['iron-plate']
    recipe['ingredients'][0]['amount'] = required
    recipe['products'][0]['amount'] = output
    state = snapshot(inventory={})
    target = machine(recipe='iron-plate', input={'iron-ore': stock}, crafting=False)
    state.factory['entities']['furnace'] = target
    with pytest.raises(ValueError, match='Unrepresentable material quantity'):
        if entry_point == 'ledger':
            SupplyLedger.capture(state, data)
        else:
            uncommitted_input(target, data, 'iron-ore')


def test_unrepresentable_inventory_rejected_by_both_paths():
    data = catalog()
    state = snapshot(inventory={})
    target = machine(recipe='iron-plate', input={'iron-ore': 10**1000})
    state.factory['entities']['furnace'] = target
    with pytest.raises(ValueError):
        SupplyLedger.capture(state, data)
    with pytest.raises(ValueError):
        uncommitted_input(target, data, 'iron-ore')


def test_duplicate_ingredients_are_rejected_without_mutation():
    data = catalog()
    recipe = data.recipes['iron-plate']
    recipe['ingredients'].append(deepcopy(recipe['ingredients'][0]))
    state = snapshot(inventory={})
    target = machine(recipe='iron-plate', input={'iron-ore': 10}, crafting=True)
    state.factory['entities']['furnace'] = target
    before = deepcopy(state)
    with pytest.raises(ValueError, match='Ambiguous'):
        SupplyLedger.capture(state, data)
    with pytest.raises(ValueError, match='Ambiguous'):
        uncommitted_input(target, data, 'iron-ore')
    assert state == before


def test_fractional_batches_and_in_flight_are_forecasts_not_spendable():
    data = catalog()
    recipe = data.recipes['iron-plate']
    recipe['ingredients'][0]['amount'] = 0.5
    recipe['products'][0]['amount'] = 1.5
    state = snapshot(inventory={'iron-ore': 2})
    target = machine(recipe='iron-plate', input={'iron-ore': 1.25}, crafting=True)
    state.factory['entities']['furnace'] = target
    ledger = SupplyLedger.capture(state, data)
    assert ledger.queued_output == {'iron-plate': 3}
    assert ledger.in_flight_output == {'iron-plate': 1.5}
    assert uncommitted_input(target, data, 'iron-ore') == 0.25
    assert ledger.carried == {'iron-ore': 2}
    assert requirements({'iron-plate': 5}, ledger.forecast_stock(), []).shortages == {'iron-plate': 0.5}
    assert requirements({'iron-plate': 1}, ledger.carried, []).shortages == {'iron-plate': 1}
