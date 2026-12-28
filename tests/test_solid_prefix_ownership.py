"""Paid route growth must be owned by the durable active attempt."""
from copy import deepcopy

import pytest

from solid_routes_fixtures import INTENTS, ROUTE, build, row
from test_solid_route_integration import Backend, Loop, controller


def test_incremental_payments_are_saved(tmp_path):
    backend = Backend(); loop = controller(backend, tmp_path)
    for count in range(1, 5):
        assert loop.step()['verified']
        assert len(loop.memory.solid_commitments[ROUTE]['parts']) == count
    assert len(backend.calls) == 4


def test_lost_ack_accepts_already_saved_payment_after_reload(tmp_path):
    backend = Backend(); backend.lost_ack = True
    loop = controller(backend, tmp_path)
    assert not loop.step()['verified']
    loop._observe()
    saved = deepcopy(loop.memory.solid_commitments)
    assert len(saved[ROUTE]['parts']) == 1
    resumed = controller(backend, tmp_path, resume=True)
    assert resumed.step()['verified']
    assert resumed.memory.solid_commitments == saved
    assert len(backend.calls) == 1


def assert_fault_and_reload(loop, backend, tmp_path, before, failures, *, intents=INTENTS):
    assert loop.memory.status == 'uncertain'
    assert loop.memory.solid_commitments == before
    assert loop.memory.failures == failures
    calls = len(backend.calls)
    resumed = Loop(backend, target='rocket_launch', policy='deterministic',
                   factory_scheduling='ready-work', tick_seconds=0,
                   checkpoint=str(backend.checkpoint), resume_controller=True,
                   solid_intents=intents)
    assert resumed.step()['status'] == 'uncertain'
    assert resumed.memory.solid_commitments == before
    assert resumed.memory.failures == failures
    assert len(backend.calls) == calls


def test_unsolicited_extension_is_not_adopted(tmp_path):
    backend = Backend(); loop = controller(backend, tmp_path)
    assert loop.step()['verified']
    loop.memory.failures['earlier-project'] = 2
    before, failures = deepcopy(loop.memory.solid_commitments), deepcopy(loop.memory.failures)
    build(backend.state)
    loop.step()
    assert_fault_and_reload(loop, backend, tmp_path, before, failures)


@pytest.mark.parametrize('fault', ['wrong_receipt', 'two_parts'])
@pytest.mark.parametrize('prior', [False, True])
def test_pending_payment_cannot_authorize_other_growth(tmp_path, fault, prior):
    backend = Backend(); loop = controller(backend, tmp_path)
    if prior:
        assert loop.step()['verified']
    loop.memory.failures['earlier-project'] = 2
    before, failures = deepcopy(loop.memory.solid_commitments), deepcopy(loop.memory.failures)
    def corrupt():
        if fault == 'wrong_receipt':
            part = backend.calls[-1][1]['part']
            row(backend.state)['parts'][part]['receipt'] = 'unrelated-receipt'
        else:
            build(backend.state)
    backend.post_dispatch = corrupt
    loop.step()
    assert_fault_and_reload(loop, backend, tmp_path, before, failures)


def test_later_invalid_route_does_not_persist_earlier_payment(tmp_path):
    backend = Backend()
    other = deepcopy(row(backend.state))
    other.update(route='solid:15001:15002:iron-gear-wheel:input', layout='second-layout')
    for name, unit in [('source', 15001), ('target', 15002)]:
        endpoint = other[name]
        entity = deepcopy(backend.state.factory['entities'][endpoint['role']])
        endpoint.update(role='second:' + name, unit_number=unit)
        endpoint['position']['y'] += 20
        for corner in endpoint['bounds'].values(): corner['y'] += 20
        entity.update(unit_number=unit, position=deepcopy(endpoint['position']))
        backend.state.factory['entities'][endpoint['role']] = entity
    for step in other['steps']: step['position']['y'] += 20
    backend.state.factory['solid_routes']['routes'][other['route']] = other
    backend.state.factory['solid_routes']['diagnostics'].append(
        {'intent_index': 2, 'state': 'proposed', 'reason': 'ready_layout'})
    intents = deepcopy(INTENTS) + [{'source': 'second:source', 'target': 'second:target',
                                    'item': 'iron-gear-wheel', 'destination': 'input'}]
    backend.checkpoint = tmp_path / 'solid-checkpoint.json'
    loop = Loop(backend, target='rocket_launch', policy='deterministic',
                factory_scheduling='ready-work', tick_seconds=0,
                checkpoint=str(backend.checkpoint), solid_intents=intents)
    loop.memory = loop.memory_type(backend.state.session_id, 'rocket_launch', active_goal='iron_smelting',
                                   completed_goals={'stockpile_fuel': 0, 'bootstrap_mining': 0},
                                   last_tick=backend.state.tick)
    loop.memory.failures['earlier-project'] = 2
    before, failures = deepcopy(loop.memory.solid_commitments), deepcopy(loop.memory.failures)
    compile_candidates = loop._compile_candidates
    def first_route_only(snapshot):
        plans, blocker = compile_candidates(snapshot)
        return [plan for plan in plans if plan.steps[0].parameters.get('route') == ROUTE], blocker
    loop._compile_candidates = first_route_only
    backend.post_dispatch = lambda: backend.state.factory['entities']['second:source'].update(recipe='different')
    loop.step()
    assert len(backend.calls) == 1 and backend.calls[0][1]['route'] == ROUTE
    assert_fault_and_reload(loop, backend, tmp_path, before, failures, intents=intents)
