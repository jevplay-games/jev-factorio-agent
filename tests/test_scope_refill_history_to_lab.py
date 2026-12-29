"""Replenishment evidence belongs to the observed native lab, not its role."""
from copy import deepcopy

import pytest

from jev_factorio.campaign_progress import ReplenishmentHistory
from jev_factorio.planning.scheduling import measured_lead
from test_campaign_supply_progress import receipt
from test_lab_lead_expiry import deliver, eligibility, setup_history


def established():
    state, data, step, clock = setup_history()
    history = ReplenishmentHistory(clock)
    deliver(history, state, data, step, clock, 1000, 1010, 'first', 1)
    deliver(history, state, data, step, clock, 1020, 1030, 'second', 1)
    assert eligibility(state, data, history)['eligible']
    assert measured_lead(state, 'red', minimum_samples=2) == 10
    return state, data, step, clock, history


def assert_cold(state, data, history):
    assert eligibility(state, data, history)['reason'] == 'insufficient_verified_replenishment_history'
    assert measured_lead(state, 'red') is None


def test_replacement_starts_cold_and_two_fresh_deliveries_restore_eligibility():
    state, data, step, clock, history = established()
    state.tick = 1040
    state.factory['entities']['utility:lab']['unit_number'] = 18
    history.observe(state, data)
    assert_cold(state, data, history)
    assert history.deliveries == {'red': 2}
    history.delivered(step, state, 'first')
    assert history.deliveries == {'red': 2}
    deliver(history, state, data, step, clock, 1050, 1060, 'third', 1)
    assert eligibility(state, data, history)['reason'] == 'insufficient_verified_replenishment_history'
    assert measured_lead(state, 'red') == 10
    deliver(history, state, data, step, clock, 1070, 1080, 'fourth', 1)
    assert eligibility(state, data, history)['eligible']
    assert history.deliveries == {'red': 4}


def test_replacement_first_seen_at_receipt_discards_pending_and_samples():
    state, data, step, clock, history = established()
    state.tick = 1040
    state.factory['entities']['utility:lab']['input']['red'] = 0
    history.observe(state, data)
    state.tick = 1050
    state.factory['entities']['utility:lab']['unit_number'] = 18
    clock.value += 1
    receipt(state, step)
    assert step.satisfied(state)
    history.delivered(step, state, 'spanning')
    assert history.deliveries == {'red': 3}
    assert_cold(state, data, history)
    history.delivered(step, state, 'spanning')
    assert history.deliveries == {'red': 3}


def test_same_unit_inventory_changes_preserve_pending_and_samples():
    state, data, step, clock, history = established()
    state.tick = 1040
    state.factory['entities']['utility:lab']['input']['red'] = 0
    history.observe(state, data)
    state.tick = 1050
    state.factory['entities']['utility:lab']['input']['red'] = 20
    history.observe(state, data)
    clock.value += 1
    receipt(state, step)
    history.delivered(step, state, 'third')
    assert history.evidence(state.tick)['red']['samples'] == 3
    assert eligibility(state, data, history)['eligible']


@pytest.mark.parametrize('identity', [None, 0, -1, True, 17.0, '17'])
def test_unusable_identity_discards_history_and_cannot_start_pending(identity):
    state, data, step, clock, history = established()
    lab = state.factory['entities']['utility:lab']
    state.tick = 1040
    lab['unit_number'] = identity
    lab['input']['red'] = 0
    history.observe(state, data)
    assert not history.evidence(state.tick)
    state.tick = 1050
    lab['unit_number'] = 17
    clock.value += 1
    receipt(state, step)
    history.delivered(step, state, 'after-invalid')
    assert_cold(state, data, history)
    assert history.deliveries == {'red': 3}


def test_disappearance_and_return_of_same_unit_does_not_restore_history():
    state, data, step, clock, history = established()
    lab = deepcopy(state.factory['entities'].pop('utility:lab'))
    state.tick = 1040
    history.observe(state, data)
    assert not history.evidence(state.tick)
    state.tick = 1050
    state.factory['entities']['utility:lab'] = lab
    history.observe(state, data)
    assert_cold(state, data, history)
    assert history.deliveries == {'red': 2}


def test_replacement_seen_on_refused_receipt_still_invalidates_estimates():
    state, data, step, clock, history = established()
    state.tick = 1040
    state.factory['entities']['utility:lab']['unit_number'] = 18
    receipt(state, step, unit_number=17)
    assert not step.satisfied(state)
    history.delivered(step, state, 'wrong-unit')
    assert history.deliveries == {'red': 2}
    assert_cold(state, data, history)


def test_research_change_discards_pending_but_preserves_verified_samples():
    state, data, step, clock, history = established()
    state.tick = 1040
    state.factory['entities']['utility:lab']['input']['red'] = 0
    history.observe(state, data)
    state.tick = 1050
    state.factory['research'] = ''
    history.observe(state, data)
    clock.value += 1
    receipt(state, step)
    history.delivered(step, state, 'after-research-change')
    assert history.deliveries == {'red': 3}
    assert history.evidence(state.tick)['red']['samples'] == 2
