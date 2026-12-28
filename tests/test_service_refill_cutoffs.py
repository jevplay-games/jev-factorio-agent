"""Offline refill-deadline boundaries for optional paid service."""
from copy import deepcopy

import pytest

from jev_factorio.planning.scheduling import research_schedule
from jev_factorio.planning.service_policy import ServiceBudget
from jev_factorio.planning.service_visits import service_visit
from test_demand_service import visit_fixture
from test_factory import machine


def scenario(offset=0):
    state, data, cell, planner, first = visit_fixture()
    state.player_position = [0, 0]
    state.factory['entities'][cell['chest_role']]['position'] = {'x': 2, 'y': 0}
    state.factory['entities'][cell['source']]['position'] = {'x': 4, 'y': 0}
    state.factory.update(research='study', research_progress=0)
    # Carried refills at the player position take 300 ticks. One red pack
    # covers both services (680), the refill (300) and the safety margin (600).
    state.inventory.update(red=19, green=18)
    data.technologies['study'] = {
        'enabled': True, 'effects': [], 'count': 100, 'energy_ticks': 1580 + offset,
        'ingredients': [{'name': 'green', 'amount': 1}, {'name': 'red', 'amount': 1}],
    }
    state.factory['entities']['utility:lab'] = machine(
        'lab', unit_number=123, input={'red': 1, 'green': 2})
    return state, data, cell, planner, first


def budget_and_step(state, cell, planner, first):
    roles = {cell['chest_role'], cell['source'], cell['parts']['inserter']['role']}
    budget = ServiceBudget(planner, first.steps[0], roles)
    step = planner._transfer(cell['source'], 'coal', 4).steps[0]
    return budget, step


@pytest.mark.parametrize(('offset', 'accepted'), [(-1, False), (0, False), (1, True)])
def test_refill_cutoff_includes_initial_travel_and_both_services(offset, accepted):
    state, data, cell, planner, first = scenario(offset)
    rows = {row['item']: row for row in research_schedule(state, data)}
    budget, step = budget_and_step(state, cell, planner, first)
    # Initial leg: 2 tiles * 20 + 300; extra leg: 2 * 20 + 300.
    finish = state.tick + 340 + 340
    assert rows['red']['amount'] and rows['red']['deadline_tick'] == finish + offset
    assert rows['green']['amount'] and rows['green']['deadline_tick'] > finish
    assert budget.deadline == rows['red']['deadline_tick']
    assert budget.first_ticks == 340
    assert budget.admit(step) is accepted
    assert budget.extra_ticks == (340 if accepted else 0)
    assert budget.summary()['rejections'] == ({} if accepted else {'research_refill_deadline': 1})


def test_refusal_does_not_move_cursor_or_spend_time_for_shorter_proposal():
    state, _, cell, planner, first = scenario()
    budget, long_step = budget_and_step(state, cell, planner, first)
    arm = cell['parts']['inserter']['role']
    state.factory['entities'][arm]['position'] = {'x': 2, 'y': 0}
    short_step = planner._transfer(arm, 'coal', 1).steps[0]
    assert not budget.admit(long_step)
    assert budget.origin == (2, 0) and budget.extra_ticks == 0
    assert budget.admit(short_step)
    assert budget.origin == (2, 0) and budget.extra_ticks == 300
    assert budget.summary()['rejections'] == {'research_refill_deadline': 1}


def test_unknown_required_pack_blocks_even_with_other_known_slack():
    state, data, cell, planner, first = scenario(1)
    del state.inventory['green']
    rows = {row['item']: row for row in research_schedule(state, data)}
    green = rows['green']
    assert green['amount'] == 18 and green['coverage_ticks'] == 3162
    assert green['lead_ticks'] is None and green['deadline_tick'] is None
    assert rows['red']['deadline_tick'] == state.tick + 681
    budget, step = budget_and_step(state, cell, planner, first)
    assert budget.deadline == state.tick + 681
    assert not budget.admit(step)
    assert budget.origin == (2, 0) and budget.extra_ticks == 0
    assert budget.summary()['rejections'] == {'unknown_research_deadline': 1}
    assert service_visit(planner, first, max_steps=2) == first


@pytest.mark.parametrize(('offset', 'grouped'), [(0, False), (1, True)])
def test_paid_service_visit_keeps_first_transfer_at_cutoff_and_groups_with_slack(offset, grouped):
    state, _, cell, planner, first = scenario(offset)
    before = deepcopy(state)
    assert first.steps[0].action == 'factory_extract'
    assert first.steps[0].allowed(state) and not first.steps[0].satisfied(state)
    visit = service_visit(planner, first, max_steps=2)
    assert visit.steps[0] == first.steps[0]
    assert len(visit.steps) == (2 if grouped else 1)
    if grouped:
        extra = visit.steps[1]
        assert extra.parameters['role'] == cell['source']
        assert extra.parameters['item'] == 'coal' and extra.costs == {'coal': 49}
        assert extra.allowed(state) and not extra.satisfied(state)
        assert extra.parameters['receipt'] != first.steps[0].parameters['receipt']
        assert visit.materials['service_visit']['research_deadline_tick'] == state.tick + 681
    else:
        assert visit == first
    assert state == before
