"""Pending lab demand has the same inclusive age limit at delivery."""
import pytest

from jev_factorio.campaign_progress import ReplenishmentHistory
from jev_factorio.planning.scheduling import measured_lead
from test_campaign_supply_progress import receipt
from test_lab_lead_expiry import HORIZON, deliver, eligibility, setup_history


@pytest.mark.parametrize('observe_full', [False, True])
@pytest.mark.parametrize('age', [HORIZON, HORIZON + 1])
def test_pending_age_at_verified_delivery(age, observe_full):
    state, data, step, clock = setup_history()
    history = ReplenishmentHistory(clock)
    history.observe(state, data)
    state.tick += age
    clock.value += 10
    receipt(state, step)
    state.factory['entities']['utility:lab']['input']['red'] = 100
    if observe_full:
        history.observe(state, data)
    history.delivered(step, state, 'old')
    history.delivered(step, state, 'old')
    assert history.deliveries == {'red': 1}
    assert 'red' not in history.pending
    evidence = history.evidence(state.tick)
    if age == HORIZON:
        assert evidence['red']['samples'] == 1
        assert evidence['red']['lead_ticks'] == HORIZON
    else:
        assert evidence == {}


def test_expired_pending_cannot_supply_second_lookahead_sample():
    state, data, step, clock = setup_history()
    history = ReplenishmentHistory(clock)
    history.observe(state, data)
    state.tick += HORIZON + 1
    clock.value += 10
    receipt(state, step)
    history.delivered(step, state, 'expired')
    history.delivered(step, state, 'expired')
    assert history.deliveries == {'red': 1}
    assert history.evidence(state.tick) == {}

    start = state.tick + 1
    deliver(history, state, data, step, clock, start, start + 10, 'fresh', 1)
    history.delivered(step, state, 'fresh')
    assert history.deliveries == {'red': 2}
    assert eligibility(state, data, history)['reason'] == 'insufficient_verified_replenishment_history'
    assert measured_lead(state, 'red') == 10
    assert measured_lead(state, 'red', minimum_samples=2) is None

    start = state.tick + 1
    deliver(history, state, data, step, clock, start, start + 20, 'second-fresh', 2)
    assert history.deliveries == {'red': 3}
    assert eligibility(state, data, history)['eligible']
    assert measured_lead(state, 'red', minimum_samples=2) == 20
