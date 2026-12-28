"""Receipt ownership across paid prefixes and native journal phases."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as routes
from solid_routes_fixtures import build, parameters, row
from test_solid_corridor_reservations import pair


PHASES = ['prepared', 'dispatching', 'placed']


def command(value, receipt):
    part = next(step['part'] for step in value['steps'] if step['part'] not in value['parts'])
    return {'route': value['route'], 'layout': value['layout'], 'part': part, 'receipt': receipt}


def journal(value, receipt, phase):
    value['state'] = 'building'
    value['pending'] = {'part': command(value, receipt)['part'], 'receipt': receipt, 'phase': phase}


@pytest.mark.parametrize('phase', PHASES)
def test_pending_cannot_reuse_own_paid_prefix(phase):
    state, _ = pair(horizontal=True, offset=6)
    paid = parameters(state)
    build(state, paid)
    journal(row(state), paid['receipt'], phase)
    before = deepcopy(state)
    with pytest.raises(ValueError):
        routes.routes(state)
    assert not routes.component_complete(paid, state)
    assert not routes.allowed(command(row(state), paid['receipt']), state)
    assert state == before


@pytest.mark.parametrize('phase', PHASES)
@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('kind', ['paid-pending', 'pending-pending'])
def test_cross_route_collisions_are_invalid_in_either_order(phase, reverse, kind):
    state, other = pair(horizontal=True, offset=6)
    paid = parameters(state)
    build(state, paid)
    if kind == 'pending-pending':
        journal(row(state), 'shared-pending', 'prepared')
        receipt = 'shared-pending'
    else:
        receipt = paid['receipt']
    journal(other, receipt, phase)
    rows = state.factory['solid_routes']['routes']
    if reverse:
        state.factory['solid_routes']['routes'] = dict(reversed(list(rows.items())))
    before = deepcopy(state)
    with pytest.raises(ValueError):
        routes.routes(state)
    assert not routes.component_complete(paid, state)
    assert not routes.allowed(command(other, receipt), state)
    assert state == before


@pytest.mark.parametrize('owner', ['same-paid', 'other-paid', 'other-pending'])
@pytest.mark.parametrize('phase', PHASES)
def test_command_cannot_borrow_receipt(owner, phase):
    state, other = pair(horizontal=True, offset=6)
    paid = parameters(state)
    build(state, paid)
    if owner == 'same-paid':
        target, receipt = row(state), paid['receipt']
    elif owner == 'other-paid':
        target, receipt = other, paid['receipt']
    else:
        journal(other, 'reserved-other', phase)
        target, receipt = row(state), 'reserved-other'
    assert len(routes.routes(state)) == 2
    before = deepcopy(state)
    assert not routes.allowed(command(target, receipt), state)
    assert state == before
    assert routes.allowed(command(target, 'fresh-receipt'), state)
    assert routes.component_complete(paid, state)


@pytest.mark.parametrize('phase', PHASES)
def test_only_exact_prepared_journal_can_replay(phase):
    state, _ = pair(horizontal=True, offset=6)
    build(state)
    value = row(state)
    journal(value, 'reserved', phase)
    exact = command(value, 'reserved')
    assert len(routes.routes(state)) == 2
    assert routes.allowed(exact, state) is (phase == 'prepared')
    assert not routes.allowed(command(value, 'another'), state)
    different_part = {**exact, 'part': 'send'}
    assert not routes.allowed(different_part, state)
