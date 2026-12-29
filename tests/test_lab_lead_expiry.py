"""Receipt-based replenishment evidence expires independently within an epoch."""
import pytest

from jev_factorio.campaign_progress import ReplenishmentHistory
from jev_factorio.planning.scheduling import measured_lead, future_research_eligibility
from test_campaign_supply_progress import Clock, receipt
from test_phase2_automation import lab_fixture


HORIZON = 216000


def setup_history():
    state, data, _, plan = lab_fixture()
    data.technologies['study']['ingredients'] = [{'name': 'red', 'amount': 1}]
    data.technologies['study']['energy_ticks'] = 3600
    state._coverage_margin_lookahead = True
    state.tick = 1000
    return state, data, plan.steps[0], Clock()


def deliver(history, state, data, step, clock, start, end, attempt, seconds):
    state.tick = start
    state.factory['entities']['utility:lab']['input']['red'] = 0
    history.observe(state, data)
    state.tick = end
    clock.value += seconds
    receipt(state, step)
    assert step.satisfied(state)
    history.delivered(step, state, attempt)


def eligibility(state, data, history):
    state.factory['entities']['utility:lab']['input']['red'] = 20
    state._measured_replenishment = history.evidence(state.tick)
    return future_research_eligibility(state, data)


def test_each_receipt_expires_after_inclusive_boundary():
    state, data, step, clock = setup_history()
    history = ReplenishmentHistory(clock)
    deliver(history, state, data, step, clock, 1000, 2000, 'slow', 100)
    deliver(history, state, data, step, clock, 2001, 2011, 'fast', 1)
    state.tick = 2000 + HORIZON
    row = history.evidence(state.tick)['red']
    assert (row['samples'], row['lead_ticks'], row['max_wall_seconds']) == (2, 1000, 100)
    assert eligibility(state, data, history)['eligible']
    state.tick += 1
    row = history.evidence(state.tick)['red']
    assert (row['samples'], row['lead_ticks'], row['max_wall_seconds']) == (1, 10, 1)
    assert eligibility(state, data, history)['reason'] == 'insufficient_verified_replenishment_history'
    assert measured_lead(state, 'red') == 10
    assert measured_lead(state, 'red', minimum_samples=2) is None
    state.tick = 2011 + HORIZON + 1
    assert not history.evidence(state.tick)
    assert history.deliveries == {'red': 2}


def test_expired_slow_receipt_cannot_be_revived_by_fresh_receipt():
    state, data, step, clock = setup_history()
    history = ReplenishmentHistory(clock)
    deliver(history, state, data, step, clock, 1000, 2000, 'slow', 100)
    deliver(history, state, data, step, clock, 2000 + HORIZON, 2010 + HORIZON, 'fast', 1)
    row = history.evidence(state.tick)['red']
    assert (row['samples'], row['lead_ticks'], row['max_wall_seconds']) == (1, 10, 1)
    assert eligibility(state, data, history)['reason'] == 'insufficient_verified_replenishment_history'
    assert measured_lead(state, 'red') == 10
    assert measured_lead(state, 'red', minimum_samples=2) is None


@pytest.mark.parametrize('entry', ['observe', 'delivered', 'evidence'])
def test_rollback_discards_samples_and_pending_but_keeps_receipts_and_dedup(entry):
    state, data, step, clock = setup_history()
    history = ReplenishmentHistory(clock)
    deliver(history, state, data, step, clock, 1000, 2000, 'first', 10)
    state.tick = 3000
    history.observe(state, data)
    state.tick = 1500
    if entry == 'observe':
        state.factory['entities']['utility:lab']['input']['red'] = 20
        history.observe(state, data)
    elif entry == 'delivered':
        history.delivered(step, state, 'second')
    else:
        history.evidence(state.tick)
    state.tick = 3001
    clock.value += 1
    history.delivered(step, state, 'first')  # replay remains deduplicated
    history.delivered(step, state, 'third')  # no old pending start may survive
    assert history.deliveries == {'red': 3 if entry == 'delivered' else 2}
    assert not history.evidence(state.tick)
    deliver(history, state, data, step, clock, 3002, 3012, 'fresh', 1)
    assert eligibility(state, data, history)['reason'] == 'insufficient_verified_replenishment_history'
    assert measured_lead(state, 'red') == 10
    assert measured_lead(state, 'red', minimum_samples=2) is None
