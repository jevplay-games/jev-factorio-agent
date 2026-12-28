"""Offline regression coverage for partial-coverage output source geometry."""
from copy import deepcopy

import pytest

from jev_factorio.planning.background_work import independent_candidates
from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from jev_factorio.planning.scheduling import (
    SERVICE_TICKS, TRAVEL_TICKS_PER_TILE, future_research_demands,
    future_research_eligibility, ready_research_work,
)
from test_campaign_supply_progress import lookahead
from test_factory import machine


@pytest.mark.parametrize('reverse', [False, True], ids=['near-first', 'second-first'])
@pytest.mark.parametrize('second,expected', [
    ('missing', []),
    ('beyond', []),
    ('boundary', [('green', 10)]),
    ('unrelated', [('green', 5)]),
    ('nearby', [('green', 10)]),
])
def test_all_matching_sources_must_fit_service_and_return_budget(monkeypatch, reverse, second, expected):
    state, data = lookahead()
    state.inventory = {'red': 3, 'iron-plate': 100}
    eligibility = future_research_eligibility(state, data)
    assert eligibility['eligible'] and eligibility['collection_only']
    limit = (eligibility['max_extra_service_ticks'] - SERVICE_TICKS) / (2 * TRAVEL_TICKS_PER_TILE)
    assert SERVICE_TICKS + 2 * limit * TRAVEL_TICKS_PER_TILE == eligibility['max_extra_service_ticks']
    near = machine(recipe='green', unit_number=21, output={'green': 5}, position={'x': 1, 'y': 0})
    other = machine(recipe='green', unit_number=22, output={'green': 5},
                    position={'x': limit, 'y': 0})
    if second == 'missing':
        other.pop('position')
    elif second == 'beyond':
        other['position']['x'] = limit + 0.01
    elif second == 'unrelated':
        other['output'] = {'red': 5}
        other['position']['x'] = limit + 100
    elif second == 'nearby':
        other['position']['x'] = 2
    entries = [('recipe:green', near), ('capacity:green:2', other)]
    if reverse:
        entries.reverse()
    state.factory['entities'].update(entries)
    before = deepcopy(state)

    assert future_research_demands(state, data) == expected
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    wait = planner._wait('research_progress', 'study', .1, timeout=3600, identity='waiting')
    chosen = ready_research_work(planner, wait)
    plans = independent_candidates('rocket_launch', state, data)
    if not expected:
        assert chosen == wait
        assert plans == []
    else:
        assert chosen.materials['collection_only_lookahead'] is True
        assert plans
        # The foreground frontier must stop at this paid pickup as well.
        monkeypatch.setattr(FactoryPlanner, 'plan', lambda self: wait)
        plans += ReadyWorkPlanner(data, state, 'rocket_launch').candidates()
        for plan in [chosen, *plans]:
            assert plan.materials['collection_only_lookahead'] is True
            assert len(plan.steps) == 1
            step = plan.steps[0]
            assert step.action == 'factory_extract'
            assert step.parameters['item'] == 'green'
            source = state.factory['entities'][step.parameters['role']]
            assert 0 < step.parameters['quantity'] <= source['output']['green']
    assert state == before
