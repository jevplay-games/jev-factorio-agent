from copy import deepcopy

import pytest

from jev_factorio import solid_routes
from jev_factorio.factory_contract import allowed, satisfied
from solid_routes_fixtures import ROUTE, build, commission, fixture, full, parameters, row


@pytest.fixture(params=['proposed', 'paid', 'flow'])
def scenario(request):
    state = fixture()
    command = parameters(state)
    if request.param == 'paid':
        build(state, command)
    elif request.param == 'flow':
        full(state)
        commission(state)
    return request.param, state, command


def outcomes(scenario):
    _, state, command = scenario
    return (
        allowed(solid_routes.COMMAND, command, state),
        satisfied('solid_component', '', 1, command, state, solid_routes.COMMAND),
        satisfied('solid_flow', row(state)['layout'], 3, {'role': ROUTE}, state, 'factory_wait'),
    )


def runtime():
    return {'player_index': 1, 'surface_index': 1, 'force_index': 1}


def expected(scenario):
    return {'proposed': (True, False, False), 'paid': (False, True, False),
            'flow': (False, True, True)}[scenario[0]]


@pytest.mark.parametrize('present', [False, True])
def test_matching_or_absent_runtime_preserves_valid_contract(scenario, present):
    _, state, _ = scenario
    if present:
        state.factory['acceptance_runtime'] = runtime()
    assert solid_routes.routes(state) == {ROUTE: row(state)}
    assert outcomes(scenario) == expected(scenario)


@pytest.mark.parametrize('bad_runtime', [None, [], [1], 0, 1, True, 'runtime', {}])
def test_malformed_runtime_is_rejected_without_mutation(scenario, bad_runtime):
    _, state, _ = scenario
    state.factory['acceptance_runtime'] = bad_runtime
    before = deepcopy(state)
    with pytest.raises(ValueError):
        solid_routes.routes(state)
    assert outcomes(scenario) == (False, False, False)
    assert state == before


@pytest.mark.parametrize('field,value', [(field, value) for field in
    ('player_index', 'surface_index', 'force_index') for value in (2, 0, True, 1.0, None)])
def test_runtime_identity_must_be_exact_and_matching(scenario, field, value):
    _, state, _ = scenario
    state.factory['acceptance_runtime'] = runtime()
    state.factory['acceptance_runtime'][field] = value
    before = deepcopy(state)
    with pytest.raises(ValueError):
        solid_routes.routes(state)
    assert outcomes(scenario) == (False, False, False)
    assert state == before


@pytest.mark.parametrize('alias', ['bool', 'float'])
@pytest.mark.parametrize('present', [False, True])
def test_equal_looking_snapshot_tick_is_rejected(scenario, alias, present):
    _, state, _ = scenario
    if present:
        state.factory['acceptance_runtime'] = runtime()
    if alias == 'bool':
        state.tick = True
        state.factory['solid_routes']['tick'] = 1
    else:
        state.tick = float(state.tick)
    before = deepcopy(state)
    with pytest.raises(ValueError):
        solid_routes.routes(state)
    assert outcomes(scenario) == (False, False, False)
    assert state == before
