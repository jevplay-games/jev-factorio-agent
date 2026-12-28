"""Synthetic paid-kit restart between verified prerequisites, not native flow proof."""
from copy import deepcopy
import json

from jev_factorio import solid_routes as contract
from jev_factorio.planning.solid_funding import acquire, project_key as project_key_for
from solid_routes_fixtures import INTENTS, ROUTE, SOURCE, row
from test_solid_kit_acquisition import kit_loop


def restart(loop, backend):
    return type(loop)(backend, target='rocket_launch', policy='deterministic',
                      factory_scheduling='ready-work', tick_seconds=0,
                      checkpoint=str(backend.checkpoint), solid_intents=INTENTS,
                      solid_science_policy=True, resume_controller=True)


def stock(backend):
    return (deepcopy(backend.state.inventory),
            deepcopy(backend.state.factory['entities'][SOURCE]['output']))


def run_to_first_payment(path, resume):
    path.mkdir()
    loop, backend = kit_loop(path)
    assert contract.remaining(row(backend.state)) == {'inserter': 2, 'transport-belt': 2}
    assert backend.state.inventory['inserter'] == backend.state.inventory['transport-belt'] == 0
    observations = []
    start_tick = backend.state.tick
    project_key = None
    for index in range(7):
        before = stock(backend)
        result = loop.step()
        assert result['verified'] and len(backend.calls) == index + 1
        observations.append((deepcopy(backend.calls[-1]), before, stock(backend)))
        funding = deepcopy(loop.memory.solid_funding)
        assert funding['started_tick'] == start_tick
        assert funding['deadline_tick'] == start_tick + 216000
        assert funding['actions'] == min(index + 1, 6)
        if index == 0:
            saved = json.loads(backend.checkpoint.read_text())
            assert saved['pending'] is None and saved['solid_funding'] == funding
            assert not row(backend.state)['parts']
            plan, estimate = acquire(row(backend.state), backend.state, loop.catalog)
            assert contract.remaining(row(backend.state)) == {'inserter': 2, 'transport-belt': 2}
            assert estimate['acquisition_actions_estimate'] == 5
            assert plan.steps[0].parameters == {'recipe': 'electronic-circuit', 'batches': 2}
            if resume:
                loop = restart(loop, backend)
                loop._observe()
                assert loop.memory.solid_funding == funding and loop.memory.pending is None
        if project_key is None:
            project_key = funding['key']
        assert funding['key'] == project_key
    loop._observe()  # The first paid prefix transfers the lock on the next observation.
    assert loop.memory.solid_funding is None and loop.memory.pending is None
    assert project_key == project_key_for(row(backend.state))
    assert contract.remaining(row(backend.state)) == {'inserter': 1, 'transport-belt': 2}
    assert loop.memory.failures == {}
    assert loop.memory.solid_commitments[ROUTE]['parts'] == row(backend.state)['parts']
    return observations, deepcopy(loop.memory.solid_commitments[ROUTE])


def test_clean_midbill_restart_matches_uninterrupted_paid_prefix(tmp_path):
    uninterrupted, original_commitment = run_to_first_payment(tmp_path / 'continuous', False)
    resumed, resumed_commitment = run_to_first_payment(tmp_path / 'resumed', True)
    assert resumed == uninterrupted
    assert resumed_commitment == original_commitment

    expected = [
        ('factory_craft', 'copper-cable', 6, {'copper-plate': -6, 'copper-cable': 6}, 0),
        ('factory_craft', 'electronic-circuit', 2,
         {'iron-plate': -2, 'copper-cable': -6, 'electronic-circuit': 2}, 0),
        ('factory_extract', 'iron-gear-wheel', 2, {'iron-gear-wheel': 2}, -2),
        ('factory_craft', 'inserter', 2,
         {'iron-plate': -2, 'iron-gear-wheel': -2, 'electronic-circuit': -2, 'inserter': 2}, 0),
        ('factory_extract', 'iron-gear-wheel', 2, {'iron-gear-wheel': 2}, -2),
        ('factory_craft', 'transport-belt', 2,
         {'iron-plate': -2, 'iron-gear-wheel': -2, 'transport-belt': 2}, 0),
        (contract.COMMAND, 'receive', 1, {'inserter': -1}, 0),
    ]
    for ((action, params), (before, source_before), (after, source_after)), (
            expected_action, item, quantity, changes, source_change) in zip(resumed, expected):
        assert action == expected_action
        if action == 'factory_craft':
            assert (params['recipe'], params['batches']) == (item, quantity)
        elif action == 'factory_extract':
            assert (params['item'], params['quantity']) == (item, quantity)
        else:
            assert params['part'] == item
        assert {key: after.get(key, 0) - before.get(key, 0)
                for key in before.keys() | after.keys()
                if after.get(key, 0) != before.get(key, 0)} == changes
        assert source_after['iron-gear-wheel'] - source_before['iron-gear-wheel'] == source_change
    assert resumed_commitment['parts']['receive']['paid'] == 1
    assert len(resumed_commitment['parts']) == 1


def test_resume_with_insufficient_observed_ingredients_cannot_spend_forecast(tmp_path):
    loop, backend = kit_loop(tmp_path)
    assert loop.step()['verified']
    funding = deepcopy(loop.memory.solid_funding)
    assert funding['actions'] == 1 and loop.memory.pending is None
    backend.state.inventory['iron-plate'] = 0
    before_stock = stock(backend)
    before_calls = deepcopy(backend.calls)
    loop = restart(loop, backend)
    restored = loop.memory_type.load(backend.checkpoint, backend.state.session_id, 'rocket_launch')
    assert restored.solid_funding == funding
    loop.step()
    assert backend.calls == before_calls and stock(backend) == before_stock
    assert not row(backend.state)['parts'] and loop.memory.pending is None
    assert ROUTE not in loop.memory.solid_commitments
