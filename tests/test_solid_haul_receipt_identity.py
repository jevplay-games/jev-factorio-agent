"""Receipt spelling must not inflate the evidence used for haul payback."""
from copy import deepcopy

import pytest

from jev_factorio.planning import solid_investment as policy
from solid_routes_fixtures import ROUTE, row
from test_solid_investment import offers, scenario, service_history


@pytest.mark.parametrize('action,index', [('factory_extract', 2), ('factory_insert', 5)])
def test_padded_older_receipt_cannot_create_third_sample_or_offer(action, index):
    state, catalog = scenario()
    history = service_history(state)
    assert history[index]['action'] == action
    history[index]['receipt'] = '0' + history[index - 1]['receipt']
    assert len({entry['id'] for entry in history}) == 6
    original = deepcopy(history)

    trip, basis, counts = policy.service_cost(row(state), history, state.tick)
    assert basis == 'estimated_round_trip_and_service'
    assert counts == {'factory_extract': 2 if index == 2 else 3,
                      'factory_insert': 2 if index == 5 else 3}
    candidates, diagnostics = offers(state, catalog, history)
    value = diagnostics['routes'][ROUTE]
    assert value['service_game_ticks'] == trip
    assert value['service_basis'] == basis and value['service_samples'] == counts
    assert not value['eligible'] and value['reason'] == 'manual_service_cheaper'
    assert candidates == []
    assert history == original


def test_canonical_zero_and_older_ticks_supply_medians_and_offer():
    state, catalog = scenario()
    history = service_history(state)
    durations = [1000, 5000, 3000, 4000, 4500, 2000]
    for entry, duration in zip(history, durations):
        entry['finished_tick'] = entry['started_tick'] + duration
        _, suffix = entry['receipt'].split(':', 1)
        entry['receipt'] = f"{max(0, entry['started_tick'] - 300)}:{suffix}"
    assert history[0]['receipt'].startswith('0:')
    assert all(int(entry['receipt'].split(':', 1)[0]) < entry['started_tick'] for entry in history)

    trip, basis, counts = policy.service_cost(row(state), history, state.tick)
    assert (trip, basis, counts) == (7000, 'verified_attempt_game_ticks',
                                    {'factory_extract': 3, 'factory_insert': 3})
    candidates, diagnostics = offers(state, catalog, history)
    value = diagnostics['routes'][ROUTE]
    assert value['eligible'] and value['reason'] == 'bounded_payback'
    assert value['service_game_ticks'] == trip and value['service_samples'] == counts
    assert len(candidates) == 1


@pytest.mark.parametrize('prefix', ['00', '0300', '+300', '٣٠٠', '301'])
def test_noncanonical_or_future_prefix_is_rejected(prefix):
    state, catalog = scenario()
    history = service_history(state)
    _, suffix = history[0]['receipt'].split(':', 1)
    history[0]['receipt'] = f'{prefix}:{suffix}'
    trip, basis, counts = policy.service_cost(row(state), history, state.tick)
    assert basis == 'estimated_round_trip_and_service'
    assert counts == {'factory_extract': 2, 'factory_insert': 3}
    candidates, diagnostics = offers(state, catalog, history)
    value = diagnostics['routes'][ROUTE]
    assert value['service_game_ticks'] == trip and not value['eligible']
    assert candidates == []


def test_scan_remains_bounded_to_most_recent_entries():
    state, _ = scenario()
    history = service_history(state)
    recent = history + [{}] * (policy.MAX_HISTORY - 1)
    _, basis, counts = policy.service_cost(row(state), recent, state.tick)
    assert basis == 'estimated_round_trip_and_service'
    assert counts == {'factory_extract': 0, 'factory_insert': 1}
