"""Fresh admission of a selected ready pickup, using offline route evidence."""
from copy import deepcopy

import pytest

from input_routes_fixtures import SOURCE
from jev_factorio.planning.input_routes import InputRoutePlanner
from jev_factorio.planning.output_buffers import OutputBufferPlanner
from test_input_route_integration import RouteLoop, controller
from test_maintenance_progress import progress_scenario


class RequiredPlateLoop(RouteLoop):
    """Pin the current requirement while retaining the real planner and step path."""
    planner = InputRoutePlanner

    def _compile_candidates(self, snapshot):
        plan = self.planner(self.catalog, snapshot, self.memory.active_goal)._need('iron-plate', 10)
        self.selected = plan
        return [plan], ''


@pytest.mark.parametrize('planner', [InputRoutePlanner, OutputBufferPlanner])
@pytest.mark.parametrize('change', ['unchanged', 'chest_unit', 'quantity', 'commissioning'])
def test_selected_ready_output_is_rechecked_before_dispatch(tmp_path, planner, change):
    backend, _ = progress_scenario(fuel=1, coal=50, science=0)
    backend.state.factory['entities']['out:chest']['output']['iron-plate'] = 10
    observations = []
    calls = []
    original_observe = backend.observe

    def observe():
        snapshot = original_observe()
        observations.append(deepcopy(snapshot))
        if len(observations) == 2:
            if change == 'chest_unit':
                snapshot.factory['entities']['out:chest']['unit_number'] = 999
            elif change == 'quantity':
                snapshot.factory['entities']['out:chest']['output']['iron-plate'] = 9
            elif change == 'commissioning':
                snapshot.factory['output_buffers']['sources'][SOURCE]['flow'] = {}
            observations[-1] = deepcopy(snapshot)
        return snapshot

    def execute(action, args):
        calls.append(('execute', action, deepcopy(args)))
        assert action == 'factory_extract'
        entity = backend.state.factory['entities'][args['role']]
        entity['output'][args['item']] -= args['quantity']
        backend.state.inventory[args['item']] = backend.state.inventory.get(args['item'], 0) + args['quantity']
        backend.state.factory['receipts'][args['receipt']] = {
            'role': args['role'], 'unit_number': entity['unit_number'],
            'item': args['item'], 'quantity': args['quantity'], 'extracting': True}
        return 'Synthetic transfer receipt'

    def act(action):
        calls.append(('act', action))
        raise AssertionError('Unexpected actor action')

    backend.observe, backend.execute, backend.act = observe, execute, act
    loop = controller(backend, tmp_path, kind=RequiredPlateLoop)
    loop.planner = planner
    loop.memory.failures['unrelated-prior-failure'] = 2
    commitments = deepcopy(loop.memory.output_commitments)
    result = loop.step()
    selected = loop.selected
    step = selected.steps[0]
    assert step.action == 'factory_extract'
    assert step.parameters['role'] == 'out:chest'
    assert step.parameters['item'] == 'iron-plate' and step.parameters['quantity'] == 10
    assert selected.materials['maintenance_policy']['reason'] == 'collect_ready_owned_output_before_upstream_refill'
    assert observations[0].factory['entities']['input:drill']['fuel']['coal'] == 1
    assert len(observations) >= 2
    expected = deepcopy(observations[0])
    if change == 'chest_unit':
        expected.factory['entities']['out:chest']['unit_number'] = 999
    elif change == 'quantity':
        expected.factory['entities']['out:chest']['output']['iron-plate'] = 9
    elif change == 'commissioning':
        expected.factory['output_buffers']['sources'][SOURCE]['flow'] = {}
    assert observations[1] == expected
    assert step.allowed(observations[0])
    assert step.allowed(observations[1]) is (change == 'unchanged')
    assert loop.memory.output_commitments == commitments
    assert loop.memory.failures['unrelated-prior-failure'] == 2
    if change == 'unchanged':
        assert result['verified'] is True
        assert len(calls) == 1 and calls[0][1:] == ('factory_extract', step.parameters)
        assert backend.state.inventory['iron-plate'] == 10
    else:
        assert calls == []
        assert result['verified'] is not True
        assert backend.state.inventory.get('iron-plate', 0) == 0
        assert loop.memory.pending is None
        if change == 'chest_unit':
            assert result['status'] == 'uncertain'
            assert loop.memory.active_plan['id'] == selected.id
        else:
            assert loop.memory.active_plan is None
            assert loop.memory.failures[selected.id] == 1
            assert any(event.get('kind') == 'plan_failed' and event.get('plan') == selected.id
                       for event in loop.memory.history)
        # A refusal cannot silently execute maintenance using the selected plan.
        assert not any(event.get('kind') == 'step_verified' for event in loop.memory.history)
