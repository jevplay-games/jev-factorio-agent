"""Paid grouped refills survive a failed post-dispatch checkpoint offline."""
import json
from copy import deepcopy
from pathlib import Path

import pytest

from jev_factorio import checkpoint_io
from test_grouped_fuel_clean_resume import DemandLoop, FuelBackend
from test_grouped_fuel_service import due_scenario
from test_input_route_integration import controller


ROLES = ('input:inserter', 'input:drill')
FAILURES = {'unrelated-plan': 2}


def setup_cycle(path):
    path.mkdir()
    state, data = due_scenario()
    backend = FuelBackend()
    backend.state = state
    backend.enable_factory = lambda: data
    loop = controller(backend, path, kind=DemandLoop)
    loop.memory.failures = deepcopy(FAILURES)
    return backend, loop


def assert_total(backend):
    gathered = sum(args['quantity'] for action, args in backend.calls
                   if action == 'factory_gather')
    assert backend.state.inventory['coal'] + sum(
        backend.state.factory['entities'][role]['fuel']['coal'] for role in ROLES
    ) == 2 + gathered


def finish_check(backend, loop):
    assert [action for action, _ in backend.calls] == [
        'factory_gather', 'factory_insert', 'factory_insert']
    assert [args['quantity'] for _, args in backend.calls] == [8, 4, 4]
    inserts = [args for action, args in backend.calls if action == 'factory_insert']
    assert {args['role'] for args in inserts} == set(ROLES)
    receipts = [args['receipt'] for args in inserts]
    assert len(set(receipts)) == 2
    assert set(backend.state.factory['receipts']) == set(receipts)
    for args in inserts:
        entity = backend.state.factory['entities'][args['role']]
        assert backend.state.factory['receipts'][args['receipt']] == {
            'role': args['role'], 'unit_number': entity['unit_number'],
            'item': 'coal', 'quantity': 4, 'extracting': False}
        assert entity['fuel']['coal'] == 5
    assert backend.state.inventory['coal'] == 0
    assert_total(backend)
    assert loop.memory.failures == FAILURES
    assert loop.memory.pending is None and loop.memory.attempt is None
    saved = json.loads(Path(loop.checkpoint).read_text())
    assert saved['failures'] == FAILURES
    assert saved['pending'] is None and saved['attempt'] is None
    return [(action, args.get('role'), args['quantity']) for action, args in backend.calls]


@pytest.mark.parametrize('interrupted_refill', [1, 2])
@pytest.mark.parametrize('withhold_receipt', [False, True])
def test_paid_refill_save_failure_requires_receipt_before_next_dispatch(
        tmp_path, monkeypatch, interrupted_refill, withhold_receipt):
    control_backend, control = setup_cycle(tmp_path / 'control')
    for _ in range(3):
        record = control.step()
        assert record['verified'] is True
    expected = finish_check(control_backend, control)

    backend, loop = setup_cycle(tmp_path / 'interrupted')
    for _ in range(interrupted_refill):
        record = loop.step()
        assert record['verified'] is True
        assert_total(backend)
    checkpoint = tmp_path / 'interrupted' / 'state.json'
    original_execute = backend.execute
    original_replace = checkpoint_io.os.replace
    prepared = None
    armed = False
    failure = OSError('injected post-refill checkpoint failure')

    def execute(action, args):
        nonlocal armed, prepared
        assert action == 'factory_insert'
        prepared = checkpoint.read_bytes()
        result = original_execute(action, args)
        armed = True
        return result

    def replace(source, destination, *args, **kwargs):
        if armed:
            raise failure
        return original_replace(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(backend, 'execute', execute)
        patch.setattr(checkpoint_io.os, 'replace', replace)
        with pytest.raises(OSError) as caught:
            loop.step()
        assert caught.value is failure
        assert checkpoint.read_bytes() == prepared
        assert len(backend.calls) == interrupted_refill + 1
        saved = json.loads(prepared)
        paid = backend.calls[-1][1]
        assert saved['pending']['action'] == 'factory_insert'
        assert saved['pending']['dispatch'] == 'prepared'
        assert saved['attempt']['action'] == 'factory_insert'
        assert saved['attempt']['receipt'] == paid['receipt']
        assert saved['failures'] == FAILURES
        assert paid['receipt'] in backend.state.factory['receipts']
        assert_total(backend)
        snapshot = deepcopy(backend.state)
        calls = deepcopy(backend.calls)
        with pytest.raises(RuntimeError, match='persistence failed'):
            loop.step()
        assert backend.calls == calls and backend.state == snapshot
        assert checkpoint.read_bytes() == prepared

    receipt = paid['receipt']
    value = backend.state.factory['receipts'].pop(receipt) if withhold_receipt else None
    resumed = controller(backend, tmp_path / 'interrupted', kind=DemandLoop, resume=True)
    if withhold_receipt:
        waiting = resumed.step()
        assert waiting['verified'] is False
        assert waiting['pending'] is not None and waiting['attempt'] is not None
        assert waiting['attempt']['id'] == saved['attempt']['id']
        assert waiting['attempt']['receipt'] == receipt
        assert backend.calls == calls
        assert_total(backend)
        backend.state.factory['receipts'][receipt] = value
    reconciled = resumed.step()
    assert reconciled['action'] == 'verify' and reconciled['verified'] is True
    assert reconciled['attempt_outcomes'][-1]['id'] == saved['attempt']['id']
    assert reconciled['pending'] is None and reconciled['attempt'] is None
    assert backend.calls == calls
    assert resumed.memory.failures == FAILURES
    assert_total(backend)
    if interrupted_refill == 1:
        final = resumed.step()
        assert final['action'] == 'factory_insert' and final['verified'] is True
    assert finish_check(backend, resumed) == expected
