"""Decision-local capital workload reuse over the synthetic investment world."""
from copy import deepcopy

import pytest

from jev_factorio import capital_controller
from jev_factorio.planning import capital
from jev_factorio.planning.input_routes import InputRoutePlanner
from jev_factorio.planning.mining_outposts import MiningOutpostPlanner
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_capital_investments import Backend, ITEM, make_loop, scenario, wait


@pytest.fixture
def expansions(monkeypatch):
    data, state = scenario()
    catalog_type = type(data)
    original = catalog_type.material_demands
    calls = []

    def counted(self, *args, **kwargs):
        if 'automation-science-pack' in args[0]:
            calls.append(deepcopy(args))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(catalog_type, 'material_demands', counted)
    return data, state, calls


def bodies(plans):
    return [plan.to_dict() for plan in plans]


@pytest.mark.parametrize('kind', [ReadyWorkPlanner, InputRoutePlanner, MiningOutpostPlanner])
@pytest.mark.parametrize('empty', [False, True])
def test_cold_and_precomputed_offers_share_one_expansion(expansions, kind, empty):
    data, state, calls = expansions
    if empty:
        state.factory['entities']['utility:lab']['input']['automation-science-pack'] = 200
    baseline = kind(data, state, 'rocket_launch')
    products = baseline._remaining_products()
    assert len(calls) == 1
    expected = bodies(capital.offers(baseline))
    assert len(calls) == 1
    assert bool(expected) is not empty
    calls.clear()
    cold = kind(data, state, 'rocket_launch')
    assert bodies(capital.offers(cold)) == expected
    assert len(calls) == 1
    assert cold._remaining_products() == products
    assert len(calls) == 1


def test_fresh_decision_recomputes_after_supply_changes(expansions):
    data, state, calls = expansions
    first = ReadyWorkPlanner(data, state, 'rocket_launch')
    before = bodies(capital.offers(first))
    assert before and len(calls) == 1
    changed = deepcopy(state)
    changed.inventory[ITEM] = 1000
    calls.clear()
    fresh = ReadyWorkPlanner(data, changed, 'rocket_launch')
    after = bodies(capital.offers(fresh))
    assert len(calls) == 1
    assert after != before
    calls.clear()
    precomputed = ReadyWorkPlanner(data, changed, 'rocket_launch')
    precomputed._remaining_products()
    assert bodies(capital.offers(precomputed)) == after
    assert len(calls) == 1


def test_composed_research_wait_frontier_matches_precomputed(expansions, monkeypatch):
    data, state, calls = expansions
    loop = make_loop(Backend(data, state), primary=lambda s: wait(data, s))
    loop.planner_type = MiningOutpostPlanner
    actual_offers = capital.offers
    counts = []

    def capture(planner):
        calls.clear()
        plans = actual_offers(planner)
        counts.append(len(calls))
        return plans

    monkeypatch.setattr(capital, 'offers', capture)
    cold, blocker = capital_controller.frontier(loop, state)
    assert counts == [1]
    assert any(capital.MARKER in (p.materials or {}) for p in cold)
    assert any(p.steps[0].action == 'factory_wait' for p in cold)

    def precomputed(planner):
        calls.clear()
        planner._remaining_products()
        plans = actual_offers(planner)
        counts.append(len(calls))
        return plans

    monkeypatch.setattr(capital, 'offers', precomputed)
    expected, expected_blocker = capital_controller.frontier(loop, state)
    assert counts == [1, 1]
    assert (bodies(cold), blocker) == (bodies(expected), expected_blocker)
