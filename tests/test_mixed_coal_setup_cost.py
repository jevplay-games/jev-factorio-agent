"""Mixed coal and downstream placement forecasts remain read-only estimates."""
from copy import deepcopy
import math

import pytest

from coal_supply_fixtures import paid_source
from solid_routes_fixtures import ROUTE, build
from test_coal_mixed_transport import Backend
from jev_factorio import coal_supply as coal
from jev_factorio.planning import coal_funding
from jev_factorio.planning.coal_supply import candidates


# Serial order: alpha source, alpha corridor, beta source, beta corridor,
# then the downstream route. These coordinates are independently enumerated
# from the mixed fixture, rather than derived from the estimator's loops.
ALPHA_SOURCE = [(5.5, -.5), (5.5, 1.5)]
ALPHA_CORRIDOR = [(8.5, -.5), (7.5, -.5), (6.5, -.5)]
BETA_SOURCE = [(5.5, 11.5), (5.5, 13.5)]
BETA_CORRIDOR = [(8.5, 11.5), (7.5, 11.5), (6.5, 11.5)]
DOWNSTREAM = [(5.5, 100.5), (4.5, 100.5), (3.5, 100.5), (2.5, 100.5)]
ACTOR = (.25, -1.75)
CARRIED = {'reason': 'complete_carried_kit'}


def mixed_snapshot():
    snapshot = Backend().state
    snapshot.player_position = ACTOR
    return snapshot


def assert_forecast(snapshot, acquisition, locations, ticks=0, actions=0):
    before = deepcopy(snapshot)
    saved_acquisition = deepcopy(acquisition)
    result = coal_funding.project_setup_cost_estimate(snapshot, acquisition)
    distance = sum(abs(a[0] - b[0]) + abs(a[1] - b[1])
                   for a, b in zip([ACTOR] + locations, locations))
    travel = math.ceil(distance * 20)
    service = len(locations) * 300
    assert result == {
        'schema': 'jev.coal-project-setup-cost-estimate.v1',
        'acquisition_ticks_estimate': ticks,
        'acquisition_actions_estimate': actions,
        'placement_count': len(locations),
        'placement_service_ticks_estimate': service,
        'placement_manhattan_distance_tiles_estimate': distance,
        'placement_travel_ticks_estimate': travel,
        'total_setup_ticks_estimate': ticks + service + travel,
        'basis': 'deterministic_funding_plus_serial_manhattan_service_policy',
        'measured': False,
        'native_payback_proven': False,
        'mutation_authorized': False,
    }
    assert snapshot == before
    assert acquisition == saved_acquisition
    return result


@pytest.mark.parametrize(('acquisition', 'ticks', 'actions'), [
    (CARRIED, 0, 0),
    ({'reason': 'acquisition_required', 'acquisition_game_ticks_estimate': 1250,
      'acquisition_actions_estimate': 3}, 1250, 3),
])
def test_mixed_unpaid_work_includes_downstream(acquisition, ticks, actions):
    snapshot = mixed_snapshot()
    if ticks:
        # This scenario needs inserters; acquisition is a supplied planner forecast.
        snapshot.inventory['inserter'] = 0
    else:
        assert snapshot.inventory['inserter'] >= 6
    locations = ALPHA_SOURCE + ALPHA_CORRIDOR + BETA_SOURCE + BETA_CORRIDOR + DOWNSTREAM
    assert len(locations) == 14
    assert_forecast(snapshot, acquisition, locations, ticks, actions)


def test_paid_downstream_prefix_is_not_placed_again():
    snapshot = mixed_snapshot()
    build(snapshot)
    snapshot.factory['coal_supply']['tick'] = snapshot.tick
    assert list(snapshot.factory['solid_routes']['routes'][ROUTE]['parts']) == ['receive']
    locations = ALPHA_SOURCE + ALPHA_CORRIDOR + BETA_SOURCE + BETA_CORRIDOR + DOWNSTREAM[1:]
    assert len(locations) == 13
    assert_forecast(snapshot, CARRIED, locations)


def test_registered_coal_corridor_is_counted_once_and_paid_cells_are_excluded(monkeypatch):
    snapshot = mixed_snapshot()
    plan = next(p for p in candidates(snapshot, 'iron_smelting')
                if p.steps[0].parameters['target'] == 'alpha')
    paid_source(snapshot, plan.steps[0].parameters)
    rows = coal.sources(snapshot)
    route = coal.route_for(rows['alpha'], snapshot)
    assert route is not None and not route['parts']
    # The public fresh-proposal gate intentionally rejects any paid source.
    before = deepcopy(snapshot)
    with pytest.raises(ValueError, match='fresh unstarted powered bundle'):
        coal_funding.project_setup_cost_estimate(snapshot, CARRIED)
    assert snapshot == before
    # Isolate the accounting branch for a valid registered continuation; all
    # route validation and the real estimator remain in force.
    monkeypatch.setattr(coal_funding, 'proposal', lambda current: coal.sources(current))
    locations = ALPHA_SOURCE[1:] + ALPHA_CORRIDOR + BETA_SOURCE + BETA_CORRIDOR + DOWNSTREAM
    assert len(locations) == 13
    assert_forecast(snapshot, CARRIED, locations)


def test_missing_actor_position_is_rejected_without_mutation():
    snapshot = mixed_snapshot()
    snapshot.player_position = None
    before = deepcopy(snapshot)
    with pytest.raises(ValueError, match='lacks current actor position'):
        coal_funding.project_setup_cost_estimate(snapshot, CARRIED)
    assert snapshot == before


def test_excessive_travel_is_rejected_without_mutation():
    snapshot = mixed_snapshot()
    snapshot.player_position = (1_000_000, 1_000_000)
    before = deepcopy(snapshot)
    with pytest.raises(ValueError, match='exceeds the supported horizon'):
        coal_funding.project_setup_cost_estimate(snapshot, CARRIED)
    assert snapshot == before
