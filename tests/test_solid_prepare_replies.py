"""Prepare replies must bind each native action to its requested part."""
import json
from types import SimpleNamespace

import pytest

from jev_factorio import solid_routes as routes
from jev_factorio.backends import solid_routes as adapter_module
from jev_factorio.backends.solid_routes import SolidRouteFactory
from test_solid_route_wire import wire


@pytest.fixture
def fake_native():
    calls = []
    native = SimpleNamespace(
        backend=SimpleNamespace(_fair=SimpleNamespace(
            approach=lambda position, name: calls.append(('approach', position.x, position.y, name)))),
        command=lambda _: None,
    )
    def call(action, parameters):
        calls.append((action, parameters))
        if action == 'prepare_solid_route':
            return json.dumps(native.reply)
    native.call = call
    factory = SolidRouteFactory(native, [{'source': 'a', 'target': 'b', 'item': 'coal', 'destination': 'fuel'}])
    calls.clear()
    return factory, native, calls


def parameters(part):
    return {'route': 'route', 'layout': 'layout', 'part': part, 'receipt': 'receipt'}


@pytest.mark.parametrize('part,name', [('receive', 'inserter'), ('send', 'inserter'), ('belt:2', 'transport-belt')])
@pytest.mark.parametrize('paid', [False, True])
def test_valid_reply_orders_calls_and_decodes_once(fake_native, monkeypatch, part, name, paid):
    factory, native, calls = fake_native
    native.reply = {'name': name, 'position': {'x': 2.5, 'y': -1.5}}
    if paid:
        native.reply['already_paid'] = True
    original = adapter_module.decode_native
    decoded = []
    def decode(value):
        decoded.append(value)
        return original(value)
    monkeypatch.setattr(adapter_module, 'decode_native', decode)
    p = parameters(part)
    result = factory.execute(routes.COMMAND, p)
    expected = [('prepare_solid_route', p)]
    if not paid:
        expected += [('approach', 2.5, -1.5, name), ('build_solid_route', p)]
    assert calls == expected
    assert len(decoded) == 1
    assert 'require observation' in result


@pytest.mark.parametrize('part,name', [('receive', 'inserter'), ('send', 'inserter'), ('belt:2', 'transport-belt')])
@pytest.mark.parametrize('paid', [False, True])
@pytest.mark.parametrize('malformation', [
    'wrong_name', 'missing_name', 'missing_position', 'extra_position', 'boolean_coordinate',
    'nan_coordinate', 'infinite_coordinate', 'out_of_bounds', 'non_object_position',
    'false_marker', 'null_marker', 'numeric_marker', 'string_marker', 'extra_field',
])
def test_bad_reply_never_approaches_or_builds(fake_native, part, name, paid, malformation):
    factory, native, calls = fake_native
    reply = {'name': name, 'position': {'x': 2.5, 'y': -1.5}}
    if paid:
        reply['already_paid'] = True
    if malformation == 'wrong_name':
        reply['name'] = 'inserter' if name == 'transport-belt' else 'transport-belt'
    elif malformation == 'missing_name':
        del reply['name']
    elif malformation == 'missing_position':
        del reply['position']
    elif malformation == 'extra_position':
        reply['position']['z'] = 0
    elif malformation == 'boolean_coordinate':
        reply['position']['x'] = True
    elif malformation == 'nan_coordinate':
        reply['position']['x'] = float('nan')
    elif malformation == 'infinite_coordinate':
        reply['position']['y'] = float('inf')
    elif malformation == 'out_of_bounds':
        reply['position']['x'] = 1000001
    elif malformation == 'non_object_position':
        reply['position'] = [2.5, -1.5]
    elif malformation == 'extra_field':
        reply['paid'] = True
    else:
        reply['already_paid'] = {'false_marker': False, 'null_marker': None,
                                 'numeric_marker': 1, 'string_marker': 'true'}[malformation]
    native.reply = reply
    p = parameters(part)
    with pytest.raises(ValueError):
        factory.execute(routes.COMMAND, p)
    assert calls == [('prepare_solid_route', p)]


def test_paid_wire_replay_does_not_place_again_and_needs_observation():
    factory, state, lua, calls = wire()
    factory.observe(state)
    row = next(iter(routes.routes(state).values()))
    p = {'route': row['route'], 'layout': row['layout'], 'part': 'receive', 'receipt': 'wire-replay'}
    factory.execute(routes.COMMAND, p)
    assert not routes.component_complete(p, state)
    factory.observe(state)
    assert routes.component_complete(p, state)
    before = len(calls)
    message = factory.execute(routes.COMMAND, p)
    added = calls[before:]
    assert len(added) == 1 and 'prepare_solid_route' in added[0]
    assert lua.globals().paid_calls == 1
    assert 'require observation' in message
    factory.observe(state)
    assert routes.component_complete(p, state)
