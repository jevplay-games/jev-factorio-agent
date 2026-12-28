"""Direct construction must invalidate the real observer before native work."""
import json
from types import SimpleNamespace as NS

import pytest

from test_atomic_observation import setup
from jev_factorio.backends.input_routes import InputRouteFactory
from jev_factorio.backends.output_buffers import OutputBufferFactory
from jev_factorio.backends.mining_outposts import MiningOutpostFactory
from jev_factorio.backends.solid_routes import SolidRouteFactory
from jev_factorio.backends.native_factory import NativeFactory

CASES = [
    (InputRouteFactory, 'factory_input_build', dict(source='recipe:iron-plate', layout='l', part='drill', receipt='r', reserve_belts=0), 'input_route', 'burner-mining-drill'),
    (InputRouteFactory, 'factory_place', dict(role='growth:iron-plate', name='stone-furnace', anchor='cell-site:test'), 'production_site', 'stone-furnace'),
    (OutputBufferFactory, 'factory_buffer_build', dict(source='recipe:iron-plate', layout='l', part='chest', receipt='r'), 'output_buffer', 'wooden-chest'),
    (MiningOutpostFactory, 'factory_outpost_build', dict(resource='iron-ore', layout='l', part='chest', receipt='r'), 'mining_outpost', 'wooden-chest'),
    (SolidRouteFactory, 'factory_solid_build', dict(route='r', layout='l', part='receive', receipt='receipt'), 'solid_route', 'inserter'),
]


def wrap(cls, native):
    wrapper = cls.__new__(cls)
    wrapper.native = native
    return wrapper


@pytest.mark.parametrize('cls,action,params,kind,name', CASES)
@pytest.mark.parametrize('failure', [False, True])
@pytest.mark.parametrize('traced', [False, True])
def test_build_invalidates_before_prepare_and_next_observation(monkeypatch, cls, action, params, kind, name, failure, traced):
    backend, observer, payload, observations = setup(monkeypatch)
    original = backend._instance.rcon_client.send_command
    operations = []
    def send(command):
        if 'observation_snapshot_v2(' in command:
            return original(command)
        operations.append((command, observer._discovery_epoch))
        if 'prepare_' in command:
            return json.dumps({'name': name, 'position': {'x': 2, 'y': 3}})
        if failure and 'build_' in command:
            raise TimeoutError('ambiguous placement')
        return ''
    backend._instance.rcon_client.send_command = send
    backend._fair.approach = lambda pos, entity: operations.append(('approach', observer._discovery_epoch, entity))
    # Multiple real forwarding decorators expose attributes through __getattr__.
    inner = wrap(OutputBufferFactory, observer)
    outer = wrap(cls, inner)
    trace = []
    kwargs = {'trace': trace.append} if traced else {}
    if failure:
        with pytest.raises(TimeoutError):
            outer.execute(action, params, **kwargs)
    else:
        assert 'observation' in outer.execute(action, params, **kwargs)
    assert observer._discovery_epoch == 1
    assert '_discovery_epoch' not in vars(inner) and '_discovery_epoch' not in vars(outer)
    assert f'prepare_{kind}' in operations[0][0] and operations[0][1] == 1
    assert operations[1] == ('approach', 1, name)
    assert f'build_{kind}' in operations[2][0] and operations[2][1] == 1
    assert len(operations) == 3
    if traced:
        assert [e['stage'] for e in trace if e['status'] == 'started'] == ['entity_lookup', 'approach', 'transfer_rpc']
    backend.observe()
    assert 'observation_snapshot_v2(1,' in observations[-1]


@pytest.mark.parametrize('cls,action,params,kind,name', CASES)
def test_validation_rejects_without_native_calls_or_invalidation(monkeypatch, cls, action, params, kind, name):
    backend, observer, _, _ = setup(monkeypatch)
    factory = wrap(cls, observer)
    with pytest.raises(ValueError):
        factory.execute(action, {**params, 'unexpected': 'bad'})
    assert observer._discovery_epoch == 0


@pytest.mark.parametrize('cls,action,params,kind,name', CASES)
def test_unobserved_adapter_still_builds(monkeypatch, cls, action, params, kind, name):
    monkeypatch.setitem(__import__('sys').modules, 'fle.env', NS(Position=lambda **kw: NS(**kw)))
    calls = []
    def call(method, *args):
        calls.append(method)
        return json.dumps({'name': name, 'position': {'x': 2, 'y': 3}}) if method.startswith('prepare_') else ''
    native = NS(call=call, backend=NS(_fair=NS(approach=lambda *args: None)))
    assert 'observation' in wrap(cls, native).execute(action, params)
    assert calls == [f'prepare_{kind}', f'build_{kind}']


def test_delegated_actions_preserve_observer_policy(monkeypatch):
    backend, observer, _, _ = setup(monkeypatch)
    calls = []
    monkeypatch.setattr(NativeFactory, 'execute', lambda self, action, parameters, trace=None: calls.append((action, trace)) or 'delegated')
    factory = wrap(InputRouteFactory, wrap(MiningOutpostFactory, observer))
    trace = lambda event: None
    assert factory.execute('factory_insert', {}, trace=trace) == 'delegated'
    assert observer._discovery_epoch == 0
    assert factory.execute('factory_place', {}, trace=trace) == 'delegated'
    assert observer._discovery_epoch == 1
    assert calls == [('factory_insert', trace), ('factory_place', trace)]


@pytest.mark.parametrize('cls,action,params,kind,name', CASES)
def test_prepare_failure_invalidates_without_approach(monkeypatch, cls, action, params, kind, name):
    backend, observer, _, observations = setup(monkeypatch)
    original = backend._instance.rcon_client.send_command
    def send(command):
        if 'observation_snapshot_v2(' in command:
            return original(command)
        assert f'prepare_{kind}' in command
        assert observer._discovery_epoch == 1
        raise TimeoutError('preparation reply lost')
    backend._instance.rcon_client.send_command = send
    backend._fair.approach = lambda *args: pytest.fail('unexpected approach')
    with pytest.raises(TimeoutError):
        wrap(cls, observer).execute(action, params)
    backend.observe()
    assert 'observation_snapshot_v2(1,' in observations[-1]


def test_paid_solid_replay_invalidates_but_does_not_place(monkeypatch):
    backend, observer, _, observations = setup(monkeypatch)
    original = backend._instance.rcon_client.send_command
    calls = []
    def send(command):
        if 'observation_snapshot_v2(' in command:
            return original(command)
        calls.append(command)
        assert observer._discovery_epoch == 1
        return json.dumps({'name': 'inserter', 'position': {'x': 2, 'y': 3}, 'already_paid': True})
    backend._instance.rcon_client.send_command = send
    backend._fair.approach = lambda *args: pytest.fail('paid replay approached')
    wrap(SolidRouteFactory, observer).execute('factory_solid_build', CASES[-1][2])
    assert len(calls) == 1 and 'prepare_solid_route' in calls[0]
    backend.observe()
    assert 'observation_snapshot_v2(1,' in observations[-1]
