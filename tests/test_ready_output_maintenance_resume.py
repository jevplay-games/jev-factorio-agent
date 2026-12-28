"""Composed, offline pickup and recovery with a commissioned input route."""
from copy import deepcopy

import pytest

from input_routes_fixtures import row
from test_factory import recipe
from test_input_route_integration import RouteLoop, controller
from test_maintenance_progress import progress_scenario


def scenario(*, stocked=True, lose_ack=False):
    backend, catalog = progress_scenario(fuel=0, science=0)
    # The current research batch requires 20 plates, one for each pack.
    catalog.recipes['logistic-science-pack'] = recipe(
        'logistic-science-pack', {'iron-plate': 1})
    if not stocked:
        backend.state.factory['entities']['out:chest']['output'].clear()

    def execute(action, parameters):
        backend.calls.append((action, deepcopy(parameters)))
        assert action in {'factory_extract', 'factory_insert'}
        role, item, quantity = (parameters[k] for k in ('role', 'item', 'quantity'))
        entity = backend.state.factory['entities'][role]
        extracting = action == 'factory_extract'
        stock = entity['output' if extracting else 'fuel']
        source = stock if extracting else backend.state.inventory
        destination = backend.state.inventory if extracting else stock
        assert source.get(item, 0) >= quantity > 0
        source[item] -= quantity
        destination[item] = destination.get(item, 0) + quantity
        backend.state.factory['receipts'][parameters['receipt']] = {
            'role': role, 'item': item, 'quantity': quantity,
            'unit_number': entity['unit_number'], 'extracting': extracting,
            'tick': backend.state.tick,
        }
        if lose_ack:
            raise TimeoutError('Synthetic lost acknowledgement')
        return 'Transfer recorded'

    backend.execute = execute
    return backend


@pytest.mark.parametrize('lose_ack', [False, True])
def test_pickup_precedes_fuel_and_reconciles_checkpoint(tmp_path, lose_ack):
    backend = scenario(lose_ack=lose_ack)
    loop = controller(backend, tmp_path, kind=RouteLoop)
    loop.memory.failures['historical-project'] = 2
    first = loop.step()
    assert len(backend.calls) == 1
    action, parameters = backend.calls[0]
    assert (action, parameters['role'], parameters['item'], parameters['quantity']) == (
        'factory_extract', 'out:chest', 'iron-plate', 20)
    assert backend.state.inventory['iron-plate'] == 20
    assert backend.state.factory['entities']['out:chest']['output']['iron-plate'] == 207
    assert backend.state.factory['entities']['input:drill']['fuel']['coal'] == 0
    assert backend.state.factory['receipts'][parameters['receipt']]['quantity'] == 20
    if not lose_ack:
        assert first['verified'] is True
        assert loop.memory.failures['historical-project'] == 2
        return

    assert first['verified'] is False
    assert loop.memory.pending['dispatch'] == 'ambiguous'
    saved = RouteLoop.memory_type.load(tmp_path / 'state.json', backend.state.session_id, 'rocket_launch')
    history = deepcopy(saved.history)
    attempt_id = saved.attempt['id']
    assert saved.failures['historical-project'] == 2
    assert saved.active_plan['steps'][0]['parameters'] == parameters
    assert saved.attempt['receipt'] == parameters['receipt']
    resumed = controller(backend, tmp_path, kind=RouteLoop, resume=True)
    result = resumed.step()
    assert result['action'] == 'verify' and result['verified'] is True
    assert len(backend.calls) == 1
    assert backend.state.inventory['iron-plate'] == 20
    assert backend.state.factory['entities']['out:chest']['output']['iron-plate'] == 207
    persisted = RouteLoop.memory_type.load(tmp_path / 'state.json', backend.state.session_id, 'rocket_launch')
    assert persisted.pending is None
    assert persisted.failures['historical-project'] == 2
    assert persisted.history[:len(history)] == history
    assert persisted.attempt_outcomes[-1]['id'] == attempt_id
    assert persisted.attempt_outcomes[-1]['receipt'] == parameters['receipt']
    assert persisted.attempt_outcomes[-1]['outcome'] == 'verified'


def test_depleted_chest_requires_fuel_service(tmp_path):
    backend = scenario(stocked=False)
    loop = controller(backend, tmp_path, kind=RouteLoop)
    result = loop.step()
    assert result['verified'] is True
    assert len(backend.calls) == 1
    action, parameters = backend.calls[0]
    assert (action, parameters['role'], parameters['item']) == (
        'factory_insert', 'input:drill', 'coal')
    assert backend.state.factory['entities']['input:drill']['fuel']['coal'] == parameters['quantity'] > 0
    assert backend.state.inventory['coal'] == 50 - parameters['quantity']


def test_fault_blocks_dispatch_and_preserves_history(tmp_path):
    backend = scenario()
    row(backend.state)['state'] = 'fault'
    loop = controller(backend, tmp_path, kind=RouteLoop)
    loop.memory.failures['historical-project'] = 2
    before = deepcopy(backend.state)
    result = loop.step()
    assert result['status'] == 'uncertain'
    assert backend.calls == [] and backend.state == before
    assert loop.memory.failures['historical-project'] == 2
