"""Offline candidate isolation with paid, asymmetric coal construction prefixes."""
from copy import deepcopy

import pytest

from coal_supply_fixtures import fixture, paid_corridor, paid_source
from jev_factorio import coal_supply as coal
from jev_factorio.planning.coal_supply import candidates, source_project
from jev_factorio.planning.solid_routes import candidates as solid_candidates

GOAL = 'iron_smelting'


def proposals(state, failures=None):
    before = deepcopy(state)
    history = deepcopy(failures)
    plans = candidates(state, GOAL, failures=failures)
    assert state == before  # Includes inventory, entities, journals and paid prefixes.
    assert failures == history
    for plan in plans:
        step = plan.steps[0]
        if step.action == coal.COMMAND and step.parameters['part'] == 'drill':
            row = coal.sources(state)[step.parameters['target']]
            route = coal.route_for(row, state)
            assert route and route['topology'] and len(route['parts']) == len(route['steps'])
    return plans


def target(plan):
    return plan.materials['coal_network']['target']


def fresh(state):
    state.tick += 1
    state.factory['coal_supply']['tick'] = state.tick
    state.factory['solid_routes']['tick'] = state.tick


def chest(state, name):
    plan = next(p for p in proposals(state) if target(p) == name)
    assert plan.steps[0].parameters['part'] == 'chest'
    paid_source(state, plan.steps[0].parameters)
    fresh(state)


def corridor_step(state, name):
    row = coal.sources(state)[name]
    route = coal.route_for(row, state)
    plan = next(p for p in solid_candidates(state, GOAL)
                if p.steps[0].parameters['route'] == route['route'])
    paid_corridor(state, plan.steps[0].parameters)
    fresh(state)


def complete_corridor(state, name):
    while True:
        route = coal.route_for(coal.sources(state)[name], state)
        if route['topology']:
            return
        corridor_step(state, name)


def check_isolation(state, lagging, eligible, expected_part):
    initial = proposals(state)
    blocked = next(p for p in initial if target(p) == lagging)
    assert blocked.steps[0].parameters['part'] == expected_part
    one = {blocked.id: 1, 'unrelated-history': 2}
    assert [target(p) for p in proposals(state, one)] == [target(p) for p in initial]
    blocked_receipt = blocked.steps[0].parameters['receipt']
    fresh(state)
    again = next(p for p in proposals(state, one) if target(p) == lagging)
    assert again.id == blocked.id
    assert again.steps[0].parameters['receipt'] != blocked_receipt
    exhausted = {blocked.id: 2, 'unrelated-history': 2}
    remaining = proposals(state, exhausted)
    assert [target(p) for p in remaining] == [eligible]
    assert remaining[0].id != blocked.id
    assert remaining[0].steps[0].allowed(state)
    receipt = remaining[0].steps[0].parameters['receipt']
    fresh(state)
    later = proposals(state, exhausted)
    assert len(later) == 1 and later[0].id == remaining[0].id
    assert later[0].steps[0].parameters['receipt'] != receipt
    return blocked, later[0]


def test_exhausted_chest_does_not_block_more_advanced_corridor():
    state = fixture()
    initial = proposals(state)
    assert [target(p) for p in initial] == ['alpha', 'beta']
    assert [p.id for p in initial] == [source_project(t, 'chest') for t in ('alpha', 'beta')]
    chest(state, 'alpha')
    blocked, remaining = check_isolation(state, 'beta', 'alpha', 'chest')
    assert blocked.id == source_project('beta', 'chest')
    assert remaining.steps[0].action == 'factory_solid_build'
    paid_corridor(state, remaining.steps[0].parameters)
    assert len(coal.route_for(coal.sources(state)['alpha'], state)['parts']) == 1


def test_exhausted_corridor_component_does_not_block_advanced_branch():
    state = fixture()
    chest(state, 'alpha')
    chest(state, 'beta')
    assert [target(p) for p in proposals(state)] == ['alpha', 'beta']
    corridor_step(state, 'alpha')
    blocked, remaining = check_isolation(state, 'beta', 'alpha', 'receive')
    assert blocked.id.startswith('solid-project:')
    assert remaining.steps[0].action == 'factory_solid_build'
    paid_corridor(state, remaining.steps[0].parameters)
    assert len(coal.route_for(coal.sources(state)['alpha'], state)['parts']) == 2


def test_exhausted_lagging_corridor_allows_drill_after_receiving_path():
    state = fixture()
    chest(state, 'alpha')
    chest(state, 'beta')
    complete_corridor(state, 'alpha')
    route = coal.route_for(coal.sources(state)['beta'], state)
    while len(route['parts']) < len(route['steps']) - 1:
        corridor_step(state, 'beta')
        route = coal.route_for(coal.sources(state)['beta'], state)
    blocked, remaining = check_isolation(state, 'beta', 'alpha', route['steps'][-1]['part'])
    assert blocked.id.startswith('solid-project:')
    assert remaining.id == source_project('alpha', 'drill')
    paid_source(state, remaining.steps[0].parameters)
    assert 'drill' in coal.sources(state)['alpha']['parts']
    assert 'drill' not in coal.sources(state)['beta']['parts']


def test_exhausted_drill_does_not_block_other_ready_drill():
    state = fixture()
    chest(state, 'alpha')
    chest(state, 'beta')
    complete_corridor(state, 'alpha')
    complete_corridor(state, 'beta')
    assert [target(p) for p in proposals(state)] == ['alpha', 'beta']
    blocked, remaining = check_isolation(state, 'beta', 'alpha', 'drill')
    assert blocked.id == source_project('beta', 'drill')
    assert remaining.id == source_project('alpha', 'drill')
    paid_source(state, remaining.steps[0].parameters)
    assert 'drill' in coal.sources(state)['alpha']['parts']
    assert 'drill' not in coal.sources(state)['beta']['parts']


@pytest.mark.parametrize('family', ['coal', 'solid'])
@pytest.mark.parametrize('phase', ['prepared', 'dispatching', 'placed'])
def test_unresolved_native_journal_suppresses_fresh_coal_proposals(family, phase):
    state = fixture()
    chest(state, 'alpha')
    chest(state, 'beta')
    assert proposals(state)
    if family == 'coal':
        row = coal.sources(state)['alpha']
        row['pending'] = {'part': 'drill', 'receipt': 'retained-coal', 'phase': phase}
    else:
        row = coal.route_for(coal.sources(state)['alpha'], state)
        row['state'] = 'building'
        row['pending'] = {'part': row['steps'][0]['part'], 'receipt': 'retained-solid', 'phase': phase}
    assert proposals(state, {'retained-history': 2}) == []
