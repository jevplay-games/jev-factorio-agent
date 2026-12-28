"""Offline grouped-fuel handoff with changing actor and destination capacity."""
import json
from copy import deepcopy

from test_grouped_fuel_clean_resume import DemandLoop
from test_grouped_fuel_service import due_scenario
from test_input_route_integration import RouteBackend, controller


ROLES = ('input:inserter', 'input:drill')
ACTOR_CAPACITY = 3


class CapacityBackend(RouteBackend):
    def execute(self, action, args):
        self.calls.append((action, deepcopy(args)))
        quantity = args['quantity']
        space = self.state.factory['inventory_insertable']
        if action == 'factory_gather':
            assert 0 < quantity <= space['coal']
            self.state.inventory['coal'] += quantity
            space['coal'] -= quantity
        elif action == 'factory_insert' and args['item'] == 'coal':
            entity = self.state.factory['entities'][args['role']]
            assert 0 < quantity <= self.state.inventory['coal']
            assert quantity <= entity['fuel_insertable']['coal']
            self.state.inventory['coal'] -= quantity
            space['coal'] += quantity
            entity['fuel']['coal'] += quantity
            entity['fuel_insertable']['coal'] -= quantity
            assert args['receipt'] not in self.state.factory['receipts']
            self.state.factory['receipts'][args['receipt']] = {
                'role': args['role'], 'unit_number': entity['unit_number'],
                'item': 'coal', 'quantity': quantity, 'extracting': False,
            }
        else:
            raise AssertionError(f'Unexpected action: {action}')
        assert space['coal'] == ACTOR_CAPACITY - self.state.inventory['coal']
        self.state.tick += 1
        for key in ('input_routes', 'output_buffers'):
            self.state.factory[key]['tick'] = self.state.tick
        return 'Synthetic action returned; verify fresh state'


def run_trip(path, restart):
    path.mkdir()
    state, data = due_scenario()
    state.factory['inventory_insertable'] = {'coal': ACTOR_CAPACITY}
    for role in ROLES:
        state.factory['entities'][role]['fuel']['coal'] = 0
        state.factory['entities'][role]['fuel_insertable'] = {'coal': 5}
    backend = CapacityBackend()
    backend.state = state
    backend.enable_factory = lambda: data
    loop = controller(backend, path, kind=DemandLoop)
    failures = {'unrelated-plan': 2}
    loop.memory.failures = deepcopy(failures)
    initial_total = state.inventory['coal'] + sum(
        state.factory['entities'][role]['fuel']['coal'] for role in ROLES)
    records = []
    receipts = set()
    for index in range(10):
        coal_before = state.inventory['coal']
        space_before = state.factory['inventory_insertable']['coal']
        calls_before = len(backend.calls)
        record = loop.step()
        assert len(backend.calls) == calls_before + 1
        action, args = backend.calls[-1]
        assert record['action'] == action and record['verified'] is True
        assert record['pending'] is None and record['attempt'] is None
        assert loop.memory.pending is None and loop.memory.attempt is None
        assert loop.memory.failures == failures
        outcome = record['attempt_outcomes'][-1]
        assert outcome['action'] == action and outcome['outcome'] == 'verified'
        assert outcome['dispatch_phases']['dispatch']['status'] == 'returned'
        if action == 'factory_gather':
            assert coal_before == 0
            assert args['quantity'] <= space_before
        else:
            receipt = args['receipt']
            assert receipt not in receipts
            receipts.add(receipt)
            entity = state.factory['entities'][args['role']]
            assert record['after_state']['factory']['receipts'][receipt] == {
                'role': args['role'], 'unit_number': entity['unit_number'],
                'item': 'coal', 'quantity': args['quantity'], 'extracting': False,
            }
        records.append((action, args.get('role'), args['quantity']))
        gathered = sum(a['quantity'] for name, a in backend.calls if name == 'factory_gather')
        total = state.inventory['coal'] + sum(
            state.factory['entities'][role]['fuel']['coal'] for role in ROLES)
        assert total == initial_total + gathered
        if index == 0:
            assert action == 'factory_gather' and args['quantity'] == ACTOR_CAPACITY
            saved = json.loads((path / 'state.json').read_text())
            assert saved['pending'] is None and saved['attempt'] is None
            assert saved['failures'] == failures
            # The primary destination has less room while the controller is down.
            state.factory['entities']['input:inserter']['fuel_insertable']['coal'] = 2
            if restart:
                loop = controller(backend, path, kind=DemandLoop, resume=True)
                assert loop.memory is None
                assert len(backend.calls) == calls_before + 1
        if all(state.factory['entities'][role]['fuel']['coal'] >= 2 for role in ROLES):
            break
    else:
        raise AssertionError('Required service did not settle within ten decisions')
    assert len(receipts) == len(state.factory['receipts'])
    return records, deepcopy(state.factory['entities']), state.inventory['coal']


def test_capacity_limited_grouped_fuel_resumes_with_fresh_destination_space(tmp_path):
    control = run_trip(tmp_path / 'control', restart=False)
    resumed = run_trip(tmp_path / 'resumed', restart=True)
    assert resumed == control
    records, entities, carried = resumed
    assert records == [
        ('factory_gather', None, 3),
        ('factory_insert', 'input:inserter', 2),
        ('factory_insert', 'input:drill', 1),
        ('factory_gather', None, 3),
        ('factory_insert', 'input:drill', 3),
    ]
    assert entities['input:inserter']['fuel']['coal'] == 2
    assert entities['input:drill']['fuel']['coal'] == 4
    assert carried == 0
