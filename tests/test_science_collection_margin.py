"""Two-pack coverage boundaries for the collection-only research preview."""
from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.scheduling import (
    SAFETY_TICKS, future_research_demands, future_research_eligibility,
    measured_lead,
)
from test_campaign_supply_progress import measured
from test_deadline_scheduling import scenario
from test_factory import machine, recipe


LEADS = {'red': 100, 'blue': 200}
VISIT_TICKS = 900


def two_pack_scenario(reverse=False):
    state, data = scenario(available=2000, energy=1)
    current = data.technologies['study']
    current['count'] = 5000
    current['ingredients'] = [{'name': item, 'amount': 1} for item in
                              (('blue', 'red') if reverse else ('red', 'blue'))]
    data.recipes['blue'] = recipe('blue', {'iron-plate': 1})
    state.factory['entities']['utility:lab']['input'] = {'red': 2000, 'blue': 2000}
    state.factory['entities']['recipe:green'] = machine(
        recipe='green', unit_number=21, position={'x': 2, 'y': 0},
        input={'iron-plate': 12}, output={'green': 5}, crafting=True)
    state.inventory = {'iron-plate': 30}
    state._coverage_margin_lookahead = True
    state._measured_replenishment = {item: measured(state, lead) for item, lead in LEADS.items()}
    return state, data


@pytest.mark.parametrize('reverse', [False, True], ids=['red-first', 'blue-first'])
@pytest.mark.parametrize('limiting', ['red', 'blue'])
@pytest.mark.parametrize('offset', [0, -1], ids=['exact-margin', 'one-tick-short'])
def test_every_current_pack_must_cover_the_optional_visit(reverse, limiting, offset):
    state, data = two_pack_scenario(reverse)
    threshold = LEADS[limiting] + SAFETY_TICKS + VISIT_TICKS
    state.factory['entities']['utility:lab']['input'][limiting] = threshold + offset
    before_state, before_catalog = deepcopy(state.__dict__), deepcopy(data.__dict__)

    eligibility = future_research_eligibility(state, data)
    rows = {row['item']: row for row in eligibility['supplies']}
    assert set(rows) == set(LEADS)
    assert rows[limiting]['coverage_ticks'] == threshold + offset
    assert all(measured_lead(state, item, minimum_samples=2) == lead
               for item, lead in LEADS.items())
    assert eligibility['eligible'] is (offset == 0)
    assert eligibility['reason'] == ('measured_coverage_margin_collection_only'
                                      if offset == 0 else 'current_coverage_margin')
    if offset == 0:
        assert eligibility['collection_only'] is True
        assert eligibility['max_extra_service_ticks'] == VISIT_TICKS
    assert future_research_demands(state, data) == ([('green', 5)] if offset == 0 else [])
    assert state.__dict__ == before_state and data.__dict__ == before_catalog


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('item', ['red', 'blue'])
@pytest.mark.parametrize('invalid', ['one-sample', 'other-session'])
def test_each_pack_requires_its_own_verified_history(reverse, item, invalid):
    state, data = two_pack_scenario(reverse)
    row = state._measured_replenishment[item]
    if invalid == 'one-sample':
        row['samples'] = 1
    else:
        row['session_id'] = 'other-session'
    before = deepcopy(state.__dict__)
    eligibility = future_research_eligibility(state, data)
    assert not eligibility['eligible']
    assert eligibility['reason'] == 'insufficient_verified_replenishment_history'
    assert future_research_demands(state, data) == []
    assert state.__dict__ == before


def test_full_current_stock_uses_ordinary_preview_without_history_or_ready_output():
    state, data = two_pack_scenario()
    state.factory['entities']['utility:lab']['input'] = {'red': 5000, 'blue': 5000}
    state._measured_replenishment = {}
    state.factory['entities']['recipe:green']['output'] = {}
    eligibility = future_research_eligibility(state, data)
    assert eligibility['eligible'] and eligibility['reason'] == 'current_research_fully_fed'
    assert eligibility['collection_only'] is False
    assert future_research_demands(state, data) == [('green', 20)]


def test_partial_preview_never_spends_shared_inputs_or_forecast_output():
    state, data = two_pack_scenario()
    before = deepcopy(state.__dict__)
    ledger = SupplyLedger.capture(state, data)
    assert ledger.carried == {'iron-plate': 30}
    assert ledger.machine_inputs['iron-plate'] == 12
    assert ledger.collectible['green'] == 5
    assert ledger.queued_output['green'] == 6
    assert ledger.in_flight_output['green'] == 1
    assert future_research_demands(state, data) == [('green', 5)]
    assert state.__dict__ == before
    state.factory['entities']['recipe:green']['output'] = {}
    assert future_research_eligibility(state, data)['eligible']
    assert future_research_demands(state, data) == []
