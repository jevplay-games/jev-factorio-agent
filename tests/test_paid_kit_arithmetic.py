"""Paid-bill arithmetic must refuse unsupported catalog values without crashing."""
from copy import deepcopy

import pytest

from jev_factorio.planning import coal_funding, solid_funding
from solid_routes_fixtures import row
from test_coal_kit_funding import Backend
from test_solid_investment import scenario


def downstream():
    state, catalog = scenario()
    state.inventory.update({'inserter': 0, 'transport-belt': 100,
                            'iron-plate': 200, 'copper-plate': 200,
                            'iron-gear-wheel': 200, 'electronic-circuit': 200})
    return state, catalog


def coal():
    backend = Backend('craft')
    return backend.state, backend.data


def run(kind, state, catalog):
    if kind == 'downstream':
        return solid_funding.acquire(row(state), state, catalog)
    return coal_funding.candidate(state, catalog)


@pytest.mark.parametrize('kind,recipe', [('downstream', 'inserter'), ('coal', 'electric-mining-drill')])
@pytest.mark.parametrize('field,value', [
    ('energy', 10**400), ('energy', 1e308), ('energy', float('inf')),
    ('ingredient', 10**400), ('ingredient', 1.5),
    ('product', 10**400), ('product', 1.5),
])
def test_unusable_recipe_is_value_error_without_mutation(kind, recipe, field, value):
    state, catalog = downstream() if kind == 'downstream' else coal()
    target = catalog.recipes[recipe]
    if field == 'energy': target['energy'] = value
    elif field == 'ingredient': target['ingredients'][0]['amount'] = value
    else: target['products'][0]['amount'] = value
    before = deepcopy(state)
    with pytest.raises(ValueError):
        run(kind, state, catalog)
    assert state == before


@pytest.mark.parametrize('kind', ['downstream', 'coal'])
def test_valid_whole_float_recipe_still_offers_first_step(kind):
    state, catalog = downstream() if kind == 'downstream' else coal()
    name = 'inserter' if kind == 'downstream' else 'electric-mining-drill'
    recipe = catalog.recipes[name]
    for entry in recipe['ingredients'] + recipe['products']:
        entry['amount'] = float(entry['amount'])
    plan, estimates = run(kind, state, catalog)
    assert plan.steps[0].action == 'factory_craft'
    assert estimates['acquisition_actions_estimate'] >= 1


def test_exact_craft_horizon_and_just_over():
    state, catalog = downstream()
    recipe = catalog.recipes['inserter']
    # Service also counts toward the complete acquisition horizon.
    service = solid_funding.SERVICE_TICKS
    recipe['energy'] = (solid_funding.MAX_TICKS - service) / 60
    plan, estimates = solid_funding._acquire_bill({'inserter': 1}, 'test', state, catalog)[:2]
    assert plan.steps[0].action == 'factory_craft'
    assert estimates['acquisition_game_ticks_estimate'] == solid_funding.MAX_TICKS
    recipe['energy'] += 1 / 60
    with pytest.raises(ValueError):
        solid_funding._acquire_bill({'inserter': 1}, 'test', state, catalog)


def test_scaled_batches_obey_complete_horizon():
    state, catalog = downstream()
    recipe = catalog.recipes['inserter']
    recipe['energy'] = (solid_funding.MAX_TICKS - solid_funding.SERVICE_TICKS) / 120
    plan, estimates, _ = solid_funding._acquire_bill({'inserter': 2}, 'test', state, catalog)
    assert plan.steps[0].parameters['batches'] == 2
    assert estimates['acquisition_game_ticks_estimate'] == solid_funding.MAX_TICKS
    recipe['energy'] += 1
    with pytest.raises(ValueError):
        solid_funding._acquire_bill({'inserter': 2}, 'test', state, catalog)


def test_multiple_crafts_share_horizon():
    state, catalog = downstream()
    state.inventory['transport-belt'] = 0
    catalog.recipes['inserter']['energy'] = 2000
    catalog.recipes['transport-belt']['energy'] = 2000
    with pytest.raises(ValueError, match='Complete kit acquisition horizon'):
        solid_funding._acquire_bill({'inserter': 1, 'transport-belt': 1}, 'test', state, catalog)


def test_malformed_recipe_refuses_through_value_error():
    state, catalog = downstream()
    catalog.recipes['inserter']['ingredients'][0]['amount'] = 'bad'
    with pytest.raises(ValueError):
        run('downstream', state, catalog)
