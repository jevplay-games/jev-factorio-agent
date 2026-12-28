"""Composed science dispatch stays in flight until its own receipt arrives."""
from copy import deepcopy

import pytest

from test_input_route_integration import RouteLoop, controller
from test_maintenance_progress import progress_scenario


PACK = 'logistic-science-pack'
LAB = 'utility:lab'


def synthetic_transfer(backend, *, immediate):
    receipts = {}

    def execute(action, args):
        backend.calls.append((action, deepcopy(args)))
        assert action == 'factory_insert'
        assert (args['role'], args['item'], args['quantity']) == (LAB, PACK, 20)
        entity = backend.state.factory['entities'][LAB]
        backend.state.inventory[PACK] -= args['quantity']
        entity['input'][PACK] = entity['input'].get(PACK, 0) + args['quantity']
        receipts[args['receipt']] = {
            'role': LAB, 'unit_number': entity['unit_number'], 'item': PACK,
            'quantity': args['quantity'], 'extracting': False, 'tick': backend.state.tick,
        }
        if immediate:
            backend.state.factory.setdefault('receipts', {}).update(deepcopy(receipts))
        return 'Synthetic transfer returned'

    backend.execute = execute
    return receipts


def saved(loop, backend, tmp_path):
    return loop.memory_type.load(tmp_path / 'state.json', backend.state.session_id, 'rocket_launch')


def assert_stock(backend):
    assert backend.state.inventory[PACK] == 0
    assert backend.state.factory['entities'][LAB]['input'][PACK] == 20
    assert backend.state.inventory[PACK] + backend.state.factory['entities'][LAB]['input'][PACK] == 20


def test_immediate_lab_receipt_control(tmp_path):
    backend, _ = progress_scenario(fuel=1, coal=50, science=20)
    receipts = synthetic_transfer(backend, immediate=True)
    loop = controller(backend, tmp_path, kind=RouteLoop)
    loop.memory.failures['historical-project'] = 2
    result = loop.step()
    assert result['verified'], result
    assert len(backend.calls) == 1
    receipt = backend.calls[0][1]['receipt']
    assert receipt in receipts
    assert loop.memory.attempt_outcomes[-1]['receipt'] == receipt
    assert loop.memory.attempt_outcomes[-1]['outcome'] == 'verified'
    assert loop.memory.pending is None and loop.memory.attempt is None
    assert loop.memory.failures['historical-project'] == 2
    assert_stock(backend)


@pytest.mark.parametrize('wrong_unit', [False, True])
def test_delayed_lab_receipt_blocks_maintenance_across_resume(tmp_path, wrong_unit):
    backend, _ = progress_scenario(fuel=1, coal=50, science=20)
    receipts = synthetic_transfer(backend, immediate=False)
    loop = controller(backend, tmp_path, kind=RouteLoop)
    loop.memory.failures['historical-project'] = 2
    result = loop.step()
    assert not result['verified'], result
    assert len(backend.calls) == 1
    action, args = backend.calls[0]
    assert (action, args['role'], args['item'], args['quantity']) == ('factory_insert', LAB, PACK, 20)
    assert_stock(backend)
    checkpoint = saved(loop, backend, tmp_path)
    attempt = deepcopy(checkpoint.attempt)
    pending = deepcopy(checkpoint.pending)
    assert attempt['receipt'] == args['receipt']
    assert pending['dispatch'] == 'returned'
    assert attempt['expected_unit_number'] == 900
    active_plan = deepcopy(checkpoint.active_plan)
    reservations = deepcopy(checkpoint.reservations)
    assert not checkpoint.attempt_outcomes
    assert checkpoint.failures['historical-project'] == 2

    # The existing route now needs coal while the paid science attempt is unresolved.
    backend.state.factory['entities']['input:drill']['fuel']['coal'] = 0
    resumed = controller(backend, tmp_path, kind=RouteLoop, resume=True)
    result = resumed.step()
    assert not result['verified'], result
    assert len(backend.calls) == 1
    assert resumed.memory.pending['dispatch'] == pending['dispatch']
    assert resumed.memory.attempt['id'] == attempt['id']
    assert not resumed.memory.attempt_outcomes
    assert_stock(backend)
    checkpoint = saved(resumed, backend, tmp_path)
    assert checkpoint.attempt == attempt
    assert checkpoint.active_plan == active_plan
    assert checkpoint.reservations == reservations
    assert backend.state.inventory['coal'] == 50
    assert backend.state.factory['entities']['input:drill']['fuel']['coal'] == 0
    assert checkpoint.failures['historical-project'] == 2

    if wrong_unit:
        wrong = deepcopy(receipts[args['receipt']])
        wrong['unit_number'] += 1
        backend.state.factory.setdefault('receipts', {})[args['receipt']] = wrong
        result = resumed.step()
        assert not result['verified'], result
        assert resumed.memory.attempt['id'] == attempt['id']
        assert resumed.memory.pending is not None
        assert not resumed.memory.attempt_outcomes
        assert len(backend.calls) == 1
        assert_stock(backend)
        checkpoint = saved(resumed, backend, tmp_path)
        assert checkpoint.attempt == attempt
        assert checkpoint.active_plan == active_plan
        assert checkpoint.reservations == reservations
        assert checkpoint.failures['historical-project'] == 2

    backend.state.factory.setdefault('receipts', {}).update(deepcopy(receipts))
    result = resumed.step()
    assert result['verified'], result
    assert result['action'] == 'verify'
    assert len(backend.calls) == 1
    assert_stock(backend)
    checkpoint = saved(resumed, backend, tmp_path)
    assert checkpoint.pending is None and checkpoint.attempt is None
    assert checkpoint.attempt_outcomes[-1]['id'] == attempt['id']
    assert checkpoint.attempt_outcomes[-1]['receipt'] == args['receipt']
    assert checkpoint.attempt_outcomes[-1]['outcome'] == 'verified'
    assert checkpoint.failures['historical-project'] == 2
