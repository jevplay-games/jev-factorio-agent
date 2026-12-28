"""Unusable research observations cannot authorize a new paid corridor."""
from copy import deepcopy

import pytest

from jev_factorio.planning import solid_investment as policy
from solid_routes_fixtures import ROUTE, build
from test_solid_investment import offers, scenario, service_history


HUGE = 10**1000
PACK = 'automation-science-pack'


@pytest.mark.parametrize(('field', 'value', 'reason'), [
    ('research', [], 'current_research_unknown_or_complete'),
    ('research', {}, 'current_research_unknown_or_complete'),
    ('tech', [], 'current_research_unknown_or_complete'),
    ('progress', HUGE, 'current_research_unknown_or_complete'),
    ('progress', True, 'current_research_unknown_or_complete'),
    ('progress', float('inf'), 'current_research_unknown_or_complete'),
    ('count', HUGE, 'current_research_unknown_or_complete'),
    ('count', True, 'current_research_unknown_or_complete'),
    ('ingredients', {}, 'unsupported_research_ingredients'),
    ('ingredient_name', [], 'unsupported_research_ingredients'),
    ('ingredient_amount', HUGE, 'unsupported_research_ingredients'),
    ('ingredient_amount', True, 'unsupported_research_ingredients'),
    ('entities', [], 'research_delivery_unavailable'),
    ('lab', [], 'research_delivery_unavailable'),
    ('energy', HUGE, 'research_delivery_unavailable'),
    ('input', [], 'invalid_science_stock'),
    ('input', None, 'invalid_science_stock'),
    ('stock', HUGE, 'invalid_science_stock'),
    ('stock', float('nan'), 'invalid_science_stock'),
])
def test_bad_evidence_rejects_new_work_and_retains_paid_prefix(field, value, reason):
    state, data = scenario()
    history = service_history(state)
    selected = offers(state, data, history)[0][0]
    paid = deepcopy(state)
    build(paid, selected.steps[0].parameters)
    paid_plan = offers(paid, data, history)[0][0]

    def corrupt(s):
        tech = data.technologies['study']
        if field == 'research': s.factory['research'] = value
        elif field == 'tech': data.technologies['study'] = value
        elif field == 'progress': s.factory['research_progress'] = value
        elif field == 'count': tech['count'] = value
        elif field == 'ingredients': tech['ingredients'] = value
        elif field == 'ingredient_name': tech['ingredients'][0]['name'] = value
        elif field == 'ingredient_amount': tech['ingredients'][0]['amount'] = value
        elif field == 'entities': s.factory['entities'] = value
        elif field == 'lab': s.factory['entities']['utility:lab'] = value
        elif field == 'energy': s.factory['entities']['utility:lab']['energy'] = value
        elif field == 'input': s.factory['entities']['utility:lab']['input'] = value
        elif field == 'stock': s.factory['entities']['utility:lab']['input'][PACK] = value

    corrupt(state)
    assert policy.requirements(state, data) == ({}, reason)
    # Route ownership itself depends on the entity table, so retain it when
    # testing corridor admission and fresh dispatch.
    if field == 'entities':
        return
    before = deepcopy(state)
    assert offers(state, data, history)[0] == []
    assert not policy.fresh_permission(selected, selected.steps[0], state, data, outcomes=history)
    assert state == before
    if field != 'tech':
        corrupt(paid)
    before_paid = deepcopy(paid)
    later, diagnostics = offers(paid, data, history)
    if field in ('lab', 'input', 'stock'):
        assert later == []
        assert diagnostics['routes'][ROUTE]['reason'] == 'reservation_or_supply_invalid'
    else:
        assert len(later) == 1
        assert diagnostics['routes'][ROUTE]['reason'] == 'preserve_paid_commitment'
    assert paid == before_paid
    assert policy.fresh_permission(paid_plan, paid_plan.steps[0], paid, data, outcomes=history)


def test_large_valid_research_horizon_is_capped():
    state, data = scenario()
    data.technologies['study']['count'] = 2**53 - 1
    data.technologies['study']['ingredients'][0]['amount'] = 2**53 - 1
    demand, reason = policy.requirements(state, data)
    assert reason == 'current_research_recipe_bill'
    assert demand[PACK]['iron-gear-wheel'] == policy.HORIZON_PACKS
    history = service_history(state)
    selected = offers(state, data, history)[0][0]
    assert policy.fresh_permission(selected, selected.steps[0], state, data, outcomes=history)


@pytest.mark.parametrize('field', ['progress', 'input', 'ingredient'])
def test_bad_evidence_revokes_selected_kit_payment(field):
    state, data = scenario()
    history = service_history(state)
    state.inventory.update({'iron-plate': 200, 'copper-plate': 100,
                            'inserter': 0, 'transport-belt': 0})
    selected = offers(state, data, history)[0][0]
    assert selected.materials[policy.MARKER]['stage'] == 'kit'
    assert policy.fresh_permission(selected, selected.steps[0], state, data, outcomes=history)
    if field == 'progress':
        state.factory['research_progress'] = HUGE
    elif field == 'input':
        state.factory['entities']['utility:lab']['input'] = []
    else:
        data.technologies['study']['ingredients'][0]['name'] = []
    before = deepcopy(state)
    assert offers(state, data, history)[0] == []
    assert not policy.fresh_permission(selected, selected.steps[0], state, data, outcomes=history)
    assert state == before
