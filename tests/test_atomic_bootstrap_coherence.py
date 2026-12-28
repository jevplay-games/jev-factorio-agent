"""Primary bootstrap facts and the same-command ownership row must agree."""
from copy import deepcopy

import pytest

from jev_factorio.bootstrap_output import binding
from jev_factorio.observation import profile_backend
from test_atomic_observation import setup
from test_bootstrap_output_atomic import prepared


def paid(payload, monkeypatch):
    row = payload['_bootstrap_output_payload']['output']
    row.update(origin='native_paid_bootstrap_placement', binding_id='paid:2544:2545',
               authorization_sha256=False, historical_paid_placement_proven=True,
               paid_drill_unit=2544, paid_chest_unit=2545)
    monkeypatch.delenv('JEV_NATIVE_BOOTSTRAP_OUTPUT_WITNESS')
    monkeypatch.delenv('JEV_NATIVE_BOOTSTRAP_OUTPUT_WITNESS_SHA256')


@pytest.mark.parametrize('origin', ['legacy', 'paid'])
def test_valid_bound_drill(monkeypatch, tmp_path, origin):
    backend, native, payload, calls = prepared(monkeypatch, tmp_path)
    if origin == 'paid':
        paid(payload, monkeypatch)
    state = backend.observe()
    assert binding(state) is not None
    assert len(calls) == 1


@pytest.mark.parametrize('origin', ['legacy', 'paid'])
@pytest.mark.parametrize('repeat', [False, True])
@pytest.mark.parametrize('mismatch', ['unit', 'position', 'drop', 'disconnected'])
def test_bound_drill_mismatch_fails_without_publication(monkeypatch, tmp_path, origin, repeat, mismatch):
    backend, native, payload, calls = prepared(monkeypatch, tmp_path)
    if origin == 'paid':
        paid(payload, monkeypatch)
    if repeat:
        state = backend.observe()
    else:
        from jev_factorio.state import GameSnapshot
        state = GameSnapshot()
    before = deepcopy(state)
    old_drill = backend._drill
    old_resources = deepcopy(backend._resources)
    old_tick = getattr(native, '_coherent_tick', None)
    drill = payload['bootstrap']['drill']
    if mismatch == 'unit':
        drill['unit_number'] += 1
    elif mismatch == 'position':
        drill['position'] = {'x': drill['position']['x'] + 1, 'y': drill['position']['y']}
    elif mismatch == 'drop':
        drill['drop_position'] = {'x': drill['drop_position']['x'] + .1, 'y': drill['drop_position']['y']}
    else:
        payload['bootstrap']['output_connected'] = False
        payload['bootstrap']['iron_ore_collected'] = 0
        payload['_bootstrap_output_payload']['output']['output'] = {}
        payload['factory']['entities']['bootstrap-output:iron-ore']['output'] = {}
    with pytest.raises(ValueError), profile_backend(backend):
        backend._factory.observe(state)
    assert state.__dict__ == before.__dict__
    assert backend._drill is old_drill and backend._resources == old_resources
    assert getattr(native, '_coherent_tick', None) == old_tick
    assert len(calls) == 1 + repeat


@pytest.mark.parametrize('world', ['empty', 'disconnected'])
def test_unowned_empty_and_disconnected_worlds_are_valid(monkeypatch, world):
    backend, native, payload, calls = setup(monkeypatch)
    if world == 'disconnected':
        payload['bootstrap'].update(placed_entities=['burner-mining-drill'],
            drill=dict(name='burner-mining-drill', unit_number=1,
                       position={'x': 1, 'y': 2}, drop_position={'x': 2, 'y': 2},
                       status='no-fuel', fuel={}))
    state = backend.observe()
    assert state.drill_output_connected is False and state.iron_ore_collected == 0
    assert len(calls) == 1


@pytest.mark.parametrize('case', ['ore_without_output', 'listed_without_drill'])
@pytest.mark.parametrize('repeat', [False, True])
def test_impossible_unowned_bootstrap_rejected(monkeypatch, case, repeat):
    backend, native, payload, calls = setup(monkeypatch)
    if case == 'ore_without_output':
        payload['bootstrap'].update(placed_entities=['burner-mining-drill'],
            drill=dict(name='burner-mining-drill', unit_number=1,
                       position={'x': 1, 'y': 2}, drop_position={'x': 2, 'y': 2},
                       status='no-fuel', fuel={}))
    if repeat:
        state = backend.observe()
    else:
        from jev_factorio.state import GameSnapshot
        state = GameSnapshot()
    before = deepcopy(state)
    old_drill, old_resources = backend._drill, deepcopy(backend._resources)
    old_tick = getattr(native, '_coherent_tick', None)
    if case == 'ore_without_output':
        payload['bootstrap']['iron_ore_collected'] = 1
    else:
        payload['bootstrap']['placed_entities'] = ['burner-mining-drill']
    with pytest.raises(ValueError), profile_backend(backend):
        backend._factory.observe(state)
    assert state.__dict__ == before.__dict__
    assert backend._drill is old_drill and backend._resources == old_resources
    assert getattr(native, '_coherent_tick', None) == old_tick


@pytest.mark.parametrize('bad_field', ['entity_type', 'drill_position'])
def test_merged_validation_rejects_bad_owned_observations(monkeypatch, tmp_path, bad_field):
    backend, native, payload, calls = prepared(monkeypatch, tmp_path)
    state = backend.observe()
    before = deepcopy(state)
    old_drill, old_resources = backend._drill, deepcopy(backend._resources)
    old_tick = native._coherent_tick
    if bad_field == 'entity_type':
        payload['bootstrap']['placed_entities'].append({'unexpected': 'container'})
    else:
        position = payload['bootstrap']['drill']['position']
        payload['bootstrap']['drill']['position'] = {**position, 'x': position['x'] + 1}
    with pytest.raises(ValueError), profile_backend(backend):
        backend._factory.observe(state)
    assert state.__dict__ == before.__dict__
    assert backend._drill is old_drill and backend._resources == old_resources
    assert native._coherent_tick == old_tick
    assert len(calls) == 2
