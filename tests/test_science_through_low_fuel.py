"""Offline receipt-verified science delivery through unrelated low fuel."""
from copy import deepcopy

from test_input_route_integration import RouteLoop, controller
from test_maintenance_progress import progress_scenario


PACK = 'logistic-science-pack'
LAB = 'utility:lab'


def install_transfers(backend):
    """Apply synthetic inserts to the observed state and issue matching receipts."""
    def execute(action, args):
        backend.calls.append((action, deepcopy(args)))
        if action == 'factory_explore':
            return 'Synthetic exploration without new discoveries'
        assert action == 'factory_insert'
        item, amount = args['item'], args['quantity']
        entity = backend.state.factory['entities'][args['role']]
        assert backend.state.inventory.get(item, 0) >= amount
        backend.state.inventory[item] -= amount
        entity['input'][item] = entity['input'].get(item, 0) + amount
        backend.state.factory.setdefault('receipts', {})[args['receipt']] = {
            'role': args['role'], 'unit_number': entity['unit_number'],
            'item': item, 'quantity': amount, 'extracting': False,
            'tick': backend.state.tick,
        }
        return 'Synthetic transfer; verify observation'
    backend.execute = execute


def test_science_delivery_verified_and_not_repeated_after_resume(tmp_path):
    backend, _ = progress_scenario(fuel=0, coal=0, science=20)
    install_transfers(backend)
    loop = controller(backend, tmp_path, kind=RouteLoop)
    result = loop.step()
    assert result['verified'], result
    assert len(backend.calls) == 1
    action, args = backend.calls[0]
    assert action == 'factory_insert'
    assert (args['role'], args['item'], args['quantity']) == (LAB, PACK, 20)
    assert backend.state.inventory[PACK] == 0
    assert backend.state.factory['entities'][LAB]['input'][PACK] == 20
    assert backend.state.factory['entities']['input:drill']['fuel']['coal'] == 0
    assert backend.state.factory['entities']['out:chest']['output']['iron-plate'] == 227
    assert backend.state.factory['receipts'][args['receipt']] == {
        'role': LAB, 'unit_number': 900, 'item': PACK, 'quantity': 20,
        'extracting': False, 'tick': backend.state.tick,
    }
    assert loop.memory.pending is None and loop.memory.attempt is None
    assert result['attempt_outcomes'][-1]['outcome'] == 'verified'
    assert result['attempt_outcomes'][-1]['receipt'] == args['receipt']

    resumed = controller(backend, tmp_path, kind=RouteLoop, resume=True)
    result = resumed.step()
    assert result['status'] == 'running', result
    assert not any(action == 'factory_insert' and args['role'] == LAB
                   and args['item'] == PACK for action, args in backend.calls[1:]), result
    assert backend.state.factory['entities'][LAB]['input'][PACK] == 20
    assert backend.state.inventory[PACK] == 0


def test_missing_packs_recomputes_science_work(tmp_path):
    backend, _ = progress_scenario(fuel=0, coal=0, science=20)
    loop = controller(backend, tmp_path, kind=RouteLoop)
    plans, blocker = loop._compile_candidates(backend.state)
    assert plans and plans[0].steps[0].action == 'factory_insert', blocker
    assert plans[0].steps[0].parameters['role'] == LAB
    backend.state.inventory[PACK] = 0
    plans, blocker = loop._compile_candidates(backend.state)
    assert plans, blocker
    assert not any(p.steps[0].action == 'factory_insert'
                   and p.steps[0].parameters.get('role') == LAB
                   and p.steps[0].parameters.get('item') == PACK for p in plans)
    assert any(p.steps[0].action == 'factory_craft'
               and p.steps[0].parameters.get('recipe') == PACK for p in plans)
    assert not backend.calls
