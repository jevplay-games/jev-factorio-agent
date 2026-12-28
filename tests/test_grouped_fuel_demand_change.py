"""Offline controller continuation when owned output becomes available."""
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


class RecordingBackend(RouteBackend):
    def execute(self, action, args):
        self.calls.append((action, deepcopy(args)))
        quantity = args['quantity']
        if action == 'factory_gather':
            assert args['resource'] == 'coal'
            self.state.inventory['coal'] += quantity
        elif action in ('factory_insert', 'factory_extract'):
            entity = self.state.factory['entities'][args['role']]
            item = args['item']
            extracting = action == 'factory_extract'
            if extracting:
                entity['output'][item] -= quantity
                self.state.inventory[item] = self.state.inventory.get(item, 0) + quantity
            else:
                assert item == 'coal'
                self.state.inventory[item] -= quantity
                entity['fuel'][item] += quantity
            self.state.factory['receipts'][args['receipt']] = {
                'role': args['role'], 'unit_number': entity['unit_number'],
                'item': item, 'quantity': quantity, 'extracting': extracting,
            }
        else:
            raise AssertionError(f'Unexpected action: {action}')
        self.state.tick += 1
        for name in ('input_routes', 'output_buffers'):
            self.state.factory[name]['tick'] = self.state.tick
        return 'Synthetic action returned; verify fresh state'

    def act(self, action):
        self.calls.append(('act', action))
        return super().act(action)


def step(loop, backend):
    before = len(backend.calls)
    record = loop.step()
    assert len(backend.calls) - before <= 1
    if len(backend.calls) > before:
        assert record['action'] == backend.calls[-1][0]
        assert record['verified'] is True
        assert record['pending'] is None and record['attempt'] is None
        assert record['attempt_outcomes'][-1]['action'] == record['action']
        assert record['attempt_outcomes'][-1]['outcome'] == 'verified'
    return record


@pytest.mark.parametrize('plates_arrive', [True, False], ids=['changed', 'unchanged'])
def test_grouped_service_replans_after_reload(tmp_path, plates_arrive):
    state, data = due_scenario()
    backend = RecordingBackend()
    backend.state = state
    backend.enable_factory = lambda: data
    loop = controller(backend, tmp_path, kind=DemandLoop)

    gather = step(loop, backend)
    assert gather['action'] == 'factory_gather'
    assert backend.calls[0][1]['quantity'] == 8
    gather_outcome = deepcopy(gather['attempt_outcomes'][-1])
    assert state.inventory['coal'] == 8

    if plates_arrive:
        state.factory['entities']['out:chest']['output']['iron-plate'] = 10
    resumed = controller(backend, tmp_path, kind=DemandLoop, resume=True)
    saved = DemandLoop.memory_type.load(tmp_path / 'state.json', state.session_id, 'rocket_launch')
    assert saved.attempt_outcomes[-1] == gather_outcome
    assert saved.pending is None and saved.attempt is None

    first = step(resumed, backend)
    if plates_arrive:
        assert first['action'] == 'factory_extract'
        assert backend.calls[1][1]['role'] == 'out:chest'
        assert backend.calls[1][1]['item'] == 'iron-plate'
        assert backend.calls[1][1]['quantity'] == 10
        assert state.inventory['iron-plate'] >= 10
        assert state.inventory['coal'] == 8
        assert state.factory['entities']['out:chest']['output']['iron-plate'] == 0
        assert [action for action, _ in backend.calls] == ['factory_gather', 'factory_extract']
        assert [state.factory['entities'][role]['fuel']['coal']
                for role in ('input:inserter', 'input:drill')] == [1, 1]
        before = len(backend.calls)
        resumed.step()
        assert len(backend.calls) - before <= 1
        assert not any(action == 'factory_insert' for action, _ in backend.calls)
        assert state.inventory['coal'] == 8
    else:
        second = step(resumed, backend)
        assert second['action'] == 'factory_insert'
        assert [action for action, _ in backend.calls] == [
            'factory_gather', 'factory_insert', 'factory_insert']
        assert [(args['role'], args['item'], args['quantity']) for _, args in backend.calls[1:]] == [
            ('input:inserter', 'coal', 4), ('input:drill', 'coal', 4)]
        assert state.inventory['coal'] == 0
        assert [state.factory['entities'][role]['fuel']['coal']
                for role in ('input:inserter', 'input:drill')] == [5, 5]
    assert resumed.memory.attempt_outcomes[0] == gather_outcome
    for action, args in backend.calls[1:]:
        if action == 'act':
            continue
        receipt = state.factory['receipts'][args['receipt']]
        assert receipt == {'role': args['role'],
                           'unit_number': state.factory['entities'][args['role']]['unit_number'],
                           'item': args['item'], 'quantity': args['quantity'],
                           'extracting': action == 'factory_extract'}
