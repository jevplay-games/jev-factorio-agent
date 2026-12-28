"""Offline two-pack lab delivery through unrelated low fuel and restart."""
from test_input_route_integration import RouteLoop, controller
from test_maintenance_progress import progress_scenario
from test_science_through_low_fuel import LAB, install_transfers


FIRST = 'automation-science-pack'
SECOND = 'logistic-science-pack'


def two_pack_scenario():
    backend, data = progress_scenario(fuel=0, coal=0, science=20)
    ingredients = [{'name': FIRST, 'amount': 1}, {'name': SECOND, 'amount': 1}]
    data.technologies['study']['ingredients'] = ingredients
    data.technologies['rocket-silo']['ingredients'] = ingredients
    backend.state.inventory[FIRST] = 20
    install_transfers(backend)
    return backend


def assert_receipt(backend, args, item):
    assert backend.state.factory['receipts'][args['receipt']] == {
        'role': LAB, 'unit_number': 900, 'item': item, 'quantity': 20,
        'extracting': False, 'tick': backend.state.tick,
    }


def first_delivery(backend, tmp_path):
    loop = controller(backend, tmp_path, kind=RouteLoop)
    result = loop.step()
    assert result['verified'], result
    assert len(backend.calls) == 1
    action, args = backend.calls[0]
    assert (action, args['role'], args['item'], args['quantity']) == (
        'factory_insert', LAB, FIRST, 20)
    assert_receipt(backend, args, FIRST)
    assert backend.state.inventory[FIRST] == 0
    assert backend.state.inventory[SECOND] == 20
    assert backend.state.factory['entities'][LAB]['input'] == {FIRST: 20}
    assert result['attempt_outcomes'][-1]['outcome'] == 'verified'
    assert result['attempt_outcomes'][-1]['receipt'] == args['receipt']
    assert loop.memory.pending is None and loop.memory.attempt is None
    return args['receipt']


def test_two_pack_delivery_resumes_without_repeating_first(tmp_path):
    backend = two_pack_scenario()
    first_receipt = first_delivery(backend, tmp_path)
    resumed = controller(backend, tmp_path, kind=RouteLoop, resume=True)
    result = resumed.step()
    assert result['verified'], result
    assert len(backend.calls) == 2
    action, args = backend.calls[1]
    assert (action, args['role'], args['item'], args['quantity']) == (
        'factory_insert', LAB, SECOND, 20)
    assert args['receipt'] != first_receipt
    assert_receipt(backend, {'receipt': first_receipt}, FIRST)
    assert_receipt(backend, args, SECOND)
    assert result['attempt_outcomes'][-1]['outcome'] == 'verified'
    assert result['attempt_outcomes'][-1]['receipt'] == args['receipt']
    assert resumed.memory.pending is None and resumed.memory.attempt is None
    assert backend.state.inventory[FIRST] == backend.state.inventory[SECOND] == 0
    assert backend.state.factory['entities'][LAB]['input'] == {FIRST: 20, SECOND: 20}
    assert backend.state.factory['entities']['input:drill']['fuel']['coal'] == 0
    assert backend.state.factory['entities']['out:chest']['output']['iron-plate'] == 227


def test_missing_second_pack_on_resume_never_inserts_it(tmp_path):
    backend = two_pack_scenario()
    first_receipt = first_delivery(backend, tmp_path)
    backend.state.inventory[SECOND] = 0
    resumed = controller(backend, tmp_path, kind=RouteLoop, resume=True)
    result = resumed.step()
    assert not any(action == 'factory_insert' and args.get('role') == LAB
                   for action, args in backend.calls[1:]), result
    assert backend.state.factory['entities'][LAB]['input'] == {FIRST: 20}
    assert backend.state.inventory[FIRST] == backend.state.inventory[SECOND] == 0
    assert_receipt(backend, {'receipt': first_receipt}, FIRST)
