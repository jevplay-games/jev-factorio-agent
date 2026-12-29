"""Research preview requires a complete, unambiguous current science bill."""
from copy import deepcopy

import pytest

from jev_factorio.planning.background_work import research_demands
from jev_factorio.planning.scheduling import future_research_demands, future_research_eligibility
from test_campaign_supply_progress import measured
from test_deadline_scheduling import scenario
from test_factory import machine


def preview_scenario(measured_lookahead: bool):
    state, data = scenario(available=20 if measured_lookahead else 100, energy=100)
    pack_names = ['red', *(f'pack-{number}' for number in range(2, 9))]
    data.technologies['study']['ingredients'] = [
        {'name': item, 'amount': 1} for item in pack_names
    ]
    lab_input = state.factory['entities']['utility:lab']['input']
    lab_input.update(dict.fromkeys(pack_names, lab_input['red']))
    state.factory['entities']['recipe:green'] = machine(
        recipe='green', unit_number=21, position={'x': 2, 'y': 0}, output={'green': 5})
    state._coverage_margin_lookahead = measured_lookahead
    state._measured_replenishment = {item: measured(state, 100) for item in pack_names}
    return state, data


@pytest.mark.parametrize('measured_lookahead', [False, True], ids=['full-stock', 'measured-margin'])
@pytest.mark.parametrize('bill_issue', [
    'ninth-pack', 'invalid-amount', 'fractional-amount', 'duplicate-pack',
])
def test_incomplete_current_bill_blocks_future_research(measured_lookahead, bill_issue):
    state, data = preview_scenario(measured_lookahead)
    ingredients = data.technologies['study']['ingredients']
    if bill_issue == 'ninth-pack':
        ingredients.append({'name': 'pack-9', 'amount': 1})
    elif bill_issue == 'invalid-amount':
        ingredients[-1]['amount'] = 'unknown'
        state.factory['entities']['utility:lab']['input'].pop('pack-8')
    elif bill_issue == 'fractional-amount':
        ingredients[-1]['amount'] = 0.5
    else:
        ingredients[-1]['name'] = 'red'
    before_state, before_catalog = deepcopy(state.__dict__), deepcopy(data.__dict__)

    eligibility = future_research_eligibility(state, data)
    assert eligibility['eligible'] is False
    assert eligibility['reason'] == 'incomplete_current_research_bill'
    assert future_research_demands(state, data) == []
    assert state.__dict__ == before_state and data.__dict__ == before_catalog


@pytest.mark.parametrize('measured_lookahead', [False, True], ids=['full-stock', 'measured-margin'])
def test_fractional_research_count_blocks_preview(measured_lookahead):
    state, data = preview_scenario(measured_lookahead)
    data.technologies['study']['count'] = 99.5

    assert future_research_eligibility(state, data)['eligible'] is False
    assert future_research_demands(state, data) == []


@pytest.mark.parametrize('measured_lookahead', [False, True], ids=['full-stock', 'measured-margin'])
def test_complete_current_bill_allows_expected_preview(measured_lookahead):
    state, data = preview_scenario(measured_lookahead)

    eligibility = future_research_eligibility(state, data)
    assert eligibility['eligible'] is True
    assert eligibility['collection_only'] is measured_lookahead
    assert len(eligibility['supplies']) == 8
    if measured_lookahead:
        assert eligibility['reason'] == 'measured_coverage_margin_collection_only'
        assert future_research_demands(state, data) == [('green', 5)]
    else:
        assert eligibility['reason'] == 'current_research_fully_fed'
        assert future_research_demands(state, data) == [('green', 20)]
    assert state.factory['research'] == 'study'


@pytest.mark.parametrize('invalid_amount', ['unknown', 0.5])
def test_incomplete_current_bill_keeps_valid_refill_demand(invalid_amount):
    state, data = preview_scenario(measured_lookahead=True)
    data.technologies['study']['ingredients'][-1]['amount'] = invalid_amount
    state.factory['entities']['utility:lab']['input'].pop('pack-8')
    state.factory['entities']['utility:lab']['input']['red'] = 2

    assert future_research_eligibility(state, data)['reason'] == 'incomplete_current_research_bill'
    assert research_demands(state, data) == [('red', 18)]
    assert future_research_demands(state, data) == []
