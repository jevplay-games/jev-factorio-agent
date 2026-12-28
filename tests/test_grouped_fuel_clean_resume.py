"""Offline controller handoffs at verified grouped-fuel checkpoints."""
import json
from copy import deepcopy

import pytest

from jev_factorio.planning.input_routes import InputRoutePlanner
from test_grouped_fuel_service import due_scenario
from test_input_route_integration import RouteBackend, RouteLoop, controller


class DemandPlanner(InputRoutePlanner):
    def plan(self):
        return self._need('iron-plate', 10)


class DemandLoop(RouteLoop):
    planner_type = DemandPlanner


class FuelBackend(RouteBackend):
    def execute(self, action, args):
        self.calls.append((action, deepcopy(args)))
        if action == 'factory_gather':
            self.state.inventory['coal'] += args['quantity']
        elif action == 'factory_insert' and args['item'] == 'coal':
            self.state.inventory['coal'] -= args['quantity']
            entity = self.state.factory['entities'][args['role']]
            entity['fuel']['coal'] += args['quantity']
            assert args['receipt'] not in self.state.factory['receipts']
            self.state.factory['receipts'][args['receipt']] = {
                'role': args['role'], 'unit_number': entity['unit_number'],
                'item': 'coal', 'quantity': args['quantity'], 'extracting': False,
            }
        else:
            raise AssertionError(f'Unexpected action: {action}')
        self.state.tick += 1
        for key in ('input_routes', 'output_buffers'):
            self.state.factory[key]['tick'] = self.state.tick
        return 'Synthetic action returned; verify fresh state'


def run_cycle(path, handoff, changed):
    path.mkdir()
    state, data = due_scenario()
    if changed:
        state.factory['entities']['input:drill']['fuel']['coal'] = 0
    backend = FuelBackend()
    backend.state = state
    backend.enable_factory = lambda: data
    loop = controller(backend, path, kind=DemandLoop)
    failures = {'unrelated-plan': 2}
    loop.memory.failures = deepcopy(failures)
    public = []
    initial_total = state.inventory['coal'] + sum(
        state.factory['entities'][role]['fuel']['coal']
        for role in ('input:inserter', 'input:drill'))
    external_coal = 0
    seen_receipts = set()
    for index in range(3):
        before_calls = len(backend.calls)
        record = loop.step()
        assert len(backend.calls) == before_calls + 1
        action, args = backend.calls[-1]
        assert record['action'] == action and record['verified'] is True
        assert record['pending'] is None and record['attempt'] is None
        assert loop.memory.pending is None and loop.memory.attempt is None
        assert loop.memory.failures == failures
        outcome = record['attempt_outcomes'][-1]
        assert outcome['action'] == action and outcome['outcome'] == 'verified'
        assert outcome['dispatch_phases']['dispatch']['status'] == 'returned'
        if action == 'factory_insert':
            receipt = args['receipt']
            assert receipt not in seen_receipts
            seen_receipts.add(receipt)
            entity = state.factory['entities'][args['role']]
            assert record['after_state']['factory']['receipts'][receipt] == {
                'role': args['role'], 'unit_number': entity['unit_number'],
                'item': 'coal', 'quantity': args['quantity'], 'extracting': False,
            }
        public.append((record['action'], record['verified'], args.get('role'),
                       args['quantity']))
        gathered = sum(a['quantity'] for name, a in backend.calls if name == 'factory_gather')
        total = state.inventory['coal'] + sum(
            state.factory['entities'][role]['fuel']['coal']
            for role in ('input:inserter', 'input:drill'))
        assert total == initial_total + gathered + external_coal
        if index == handoff:
            saved = json.loads((path / 'state.json').read_text())
            assert saved['pending'] is None and saved['attempt'] is None
            assert saved['failures'] == failures
            if changed:
                # Simulate a separate supply source while the controller is down.
                assert action == 'factory_insert'
                remaining = ({'input:inserter', 'input:drill'} - {args['role']}).pop()
                assert state.factory['entities'][remaining]['fuel']['coal'] == 0
                state.factory['entities'][remaining]['fuel']['coal'] += 1
                external_coal += 1
            if path.name == 'resumed':
                loop = controller(backend, path, kind=DemandLoop, resume=True)
                assert loop.memory is None  # Loaded on the next public step.
                assert len(backend.calls) == before_calls + 1
    assert len(seen_receipts) == 2
    assert len(state.factory['receipts']) == 2
    assert state.inventory['coal'] == (1 if changed else 0)
    assert len({row['unit_number'] for row in state.factory['receipts'].values()}) == 2
    assert {state.factory['entities'][role]['fuel']['coal']
            for role in ('input:inserter', 'input:drill')} == {5}
    return public, backend.calls


@pytest.mark.parametrize(('handoff', 'changed'), [(0, False), (1, False), (1, True)])
def test_clean_grouped_fuel_checkpoint_handoffs_match_control(tmp_path, handoff, changed):
    control, _ = run_cycle(tmp_path / 'control', handoff, changed)
    resumed, calls = run_cycle(tmp_path / 'resumed', handoff, changed)
    assert resumed == control
    assert [row[0] for row in resumed] == ['factory_gather', 'factory_insert', 'factory_insert']
    assert resumed[0][3] == (9 if changed else 8)
    assert [row[3] for row in resumed[1:]] == [4, 4]
    assert {row[2] for row in resumed[1:]} == {'input:inserter', 'input:drill'}
    assert len({args['receipt'] for action, args in calls if action == 'factory_insert'}) == 2
