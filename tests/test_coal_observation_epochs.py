from copy import deepcopy
from functools import lru_cache

import pytest

from coal_supply_fixtures import fixture, full
from jev_factorio import coal_supply as coal
from jev_factorio.factory_contract import allowed


INDEXES = ('actor_index', 'surface_index', 'force_index')
EPOCH = ('session_id', 'tick', *INDEXES)


@lru_cache(maxsize=2)
def baseline(make_state):
    return make_state()


def protocol_two(state):
    data = state.factory['coal_supply']
    data['protocol'] = 2
    data['admission'] = {key: data[key] for key in EPOCH}
    data['admission'].update(protocol=1, qualified=False,
                             reason='electric_conversion_and_construction_cost_unknown')


def command(state):
    row = state.factory['coal_supply']['sources']['alpha']
    return {'target': 'alpha', 'layout': row['layout'], 'part': 'chest', 'receipt': 'epoch-test'}


@pytest.mark.parametrize('make_state', [fixture, full], ids=['unbuilt', 'complete'])
@pytest.mark.parametrize('protocol', [1, 2])
def test_matching_epochs_accept_existing_protocols(make_state, protocol):
    state = deepcopy(baseline(make_state))
    if protocol == 2:
        protocol_two(state)
    assert set(coal.sources(state)) == {'alpha', 'beta'}
    assert allowed(coal.COMMAND, command(state), state) is (make_state is fixture)


def mutations():
    for field in EPOCH:
        yield pytest.param('solid_routes', field, 'missing', id=f'solid-missing-{field}')
    yield pytest.param('solid_routes', 'session_id', 'different', id='solid-other-session')
    yield pytest.param('solid_routes', 'tick', 'stale', id='solid-stale-tick')
    for field in ('tick', *INDEXES):
        yield pytest.param('solid_routes', field, 'float', id=f'solid-float-{field}')
    for field in INDEXES:
        yield pytest.param('solid_routes', field, 'bool', id=f'solid-bool-{field}')
        yield pytest.param('solid_routes', field, 'different-index', id=f'solid-other-{field}')
    for field in EPOCH:
        yield pytest.param('admission', field, 'missing', id=f'admission-missing-{field}')
    yield pytest.param('admission', 'session_id', 'different', id='admission-other-session')
    yield pytest.param('admission', 'tick', 'stale', id='admission-stale-tick')
    for field in ('tick', *INDEXES):
        yield pytest.param('admission', field, 'float', id=f'admission-float-{field}')
    for field in INDEXES:
        yield pytest.param('admission', field, 'bool', id=f'admission-bool-{field}')
        yield pytest.param('admission', field, 'different-index', id=f'admission-other-{field}')


@pytest.mark.parametrize('make_state', [fixture, full], ids=['unbuilt', 'complete'])
@pytest.mark.parametrize('envelope,field,change', list(mutations()))
def test_unbound_epoch_rejected_without_mutation(make_state, envelope, field, change):
    state = deepcopy(baseline(make_state))
    protocol_two(state)
    data = state.factory['coal_supply']['admission'] if envelope == 'admission' else state.factory[envelope]
    if change == 'missing':
        del data[field]
    elif change == 'different':
        data[field] = 'another-session'
    elif change == 'stale':
        data[field] -= 1
    elif change == 'float':
        data[field] = float(data[field])
    elif change == 'different-index':
        data[field] += 1
    else:
        assert data[field] == 1
        data[field] = True
    before = deepcopy(state)
    with pytest.raises(ValueError):
        coal.sources(state)
    assert not allowed(coal.COMMAND, command(state), state)
    assert state == before


@pytest.mark.parametrize('make_state', [fixture, full], ids=['unbuilt', 'complete'])
@pytest.mark.parametrize('field', EPOCH)
def test_protocol_one_rejects_missing_solid_epoch(make_state, field):
    state = deepcopy(baseline(make_state))
    del state.factory['solid_routes'][field]
    with pytest.raises(ValueError):
        coal.sources(state)
    assert not allowed(coal.COMMAND, command(state), state)


@pytest.mark.parametrize('value', [None, [], 'invalid'])
def test_invalid_solid_envelope_is_rejected(value):
    state = deepcopy(baseline(fixture))
    state.factory['solid_routes'] = value
    with pytest.raises(ValueError):
        coal.sources(state)
    assert not allowed(coal.COMMAND, command(state), state)


@pytest.mark.parametrize('field', ('tick', *INDEXES))
@pytest.mark.parametrize('kind', ['float', 'bool'])
def test_coal_epoch_requires_exact_integers(field, kind):
    state = deepcopy(baseline(fixture))
    data = state.factory['coal_supply']
    if kind == 'bool':
        data[field] = True
    else:
        data[field] = float(data[field])
    with pytest.raises(ValueError):
        coal.sources(state)
    assert not allowed(coal.COMMAND, command(state), state)


@pytest.mark.parametrize('value', [True, 1.0])
def test_snapshot_tick_must_be_an_integer(value):
    state = deepcopy(baseline(fixture))
    state.tick = value
    state.factory['coal_supply']['tick'] = 1
    state.factory['solid_routes']['tick'] = 1
    with pytest.raises(ValueError):
        coal.sources(state)
    assert not allowed(coal.COMMAND, command(state), state)
