"""Primary snapshot wire ambiguity and atomic publication regressions."""
import copy
import json

import pytest

from jev_factorio.observation import MAX_PAYLOAD_BYTES, ObservationProfile, parse_snapshot
from test_atomic_observation import setup


@pytest.mark.parametrize('schema', [1, 2])
@pytest.mark.parametrize('member', [
    '"schema":0,"schema":SCHEMA',
    '"schema":SCHEMA,"tick":0,"tick":10',
    '"schema":SCHEMA,"inventory":{"coal":0,"coal":8}',
    '"schema":SCHEMA,"factory":{"receipts":{"r":{"tick":0,"tick":10}}}',
    '"schema":SCHEMA,"nested":[{"a":1,"\\u0061":2}]',
    '"schema":SCHEMA,"nested":[NaN]',
    '"schema":SCHEMA,"nested":[Infinity]',
    '"schema":SCHEMA,"nested":[-Infinity]',
    '"schema":SCHEMA,"nested":[1e999]',
    '"schema":SCHEMA,"nested":[-1e999]',
])
def test_ambiguous_or_nonfinite_primary_wire_is_rejected(schema, member):
    wire = 'JEV_SNAPSHOT|{' + member.replace('SCHEMA', str(schema)) + '}'
    with pytest.raises(ValueError) as error:
        parse_snapshot(wire, ObservationProfile(), schemas=(1, 2))
    assert wire not in str(error.value)


@pytest.mark.parametrize('schema', [1, 2])
def test_valid_primary_wire_and_recursion_boundary(schema):
    profile = ObservationProfile()
    assert parse_snapshot('JEV_SNAPSHOT|{"schema":%d,"nested":[{"n":1.5}]}' % schema,
                          profile, schemas=(1, 2))['nested'] == [{'n': 1.5}]
    depth = 20000  # Beyond the JSON decoder's C recursion limit on supported Pythons.
    wire = 'JEV_SNAPSHOT|{"schema":%d,"nested":' % schema + '[' * depth + '0' + ']' * depth + '}'
    with pytest.raises(ValueError) as error:
        parse_snapshot(wire, profile, schemas=(1, 2))
    assert wire not in str(error.value)
    assert profile.summary()['decode_ns'] > 0


def test_oversized_wire_rejected():
    with pytest.raises(ValueError):
        parse_snapshot('JEV_SNAPSHOT|{"schema":1,"x":"' + 'a' * MAX_PAYLOAD_BYTES + '"}',
                       ObservationProfile())


@pytest.mark.parametrize('old,new', [
    ('"schema": 2', '"schema": 1, "schema": 2'),
    ('"tick": 10', '"tick": 9, "tick": 10'),
    ('"coal": 8', '"coal": 0, "coal": 8'),
    ('"receipts": []', '"receipts": {"r": {"tick": 0, "tick": 10}}'),
    ('"coal": 8', '"coal": NaN, "coal": 8'),
])
def test_atomic_invalid_wire_preserves_published_state_and_recovers(monkeypatch, old, new):
    backend, native, payload, calls = setup(monkeypatch)
    payload['targets'] = {'coal': {'name': 'coal', 'position': {'x': 6, 'y': 4},
                                   'surface_index': 1}}
    good = 'JEV_SNAPSHOT|' + json.dumps(payload)
    assert old in good
    replies = iter([good, good.replace(old, new, 1), good])
    def send(command):
        calls.append(command)
        return next(replies)
    backend._instance.rcon_client.send_command = send
    first = backend.observe()
    identity, tick = native._coherent_identity, native._coherent_tick
    resources = copy.deepcopy(backend._resources)
    first_copy = copy.deepcopy(first)
    with pytest.raises(ValueError):
        backend.observe()
    assert len(calls) == 2
    assert native._coherent_identity == identity and native._coherent_tick == tick
    assert backend._resources == resources and first == first_copy
    recovered = backend.observe()
    assert len(calls) == 3
    assert recovered.inventory == first.inventory and recovered.nearby_resources == first.nearby_resources
    assert native._coherent_identity == identity and backend._resources == resources


@pytest.mark.parametrize('number', ['NaN', 'Infinity', '-Infinity', '1e999', '-1e999'])
def test_nonfinite_error_identifies_only_the_affected_capacity(number):
    for member, message in [
        ('"inventory_capacity":{"items":{"coal":BAD}}', 'Invalid atomic inventory capacity'),
        ('"inventory_capacity":{"tick":BAD}', 'Invalid atomic inventory capacity'),
        ('"factory":{"entities":{"1":{"fuel_insertable":{"coal":BAD}}}}', 'Invalid atomic capacity'),
        ('"inventory_capacity":{"items":{"coal":1}},"other":BAD', 'Invalid native observation JSON'),
    ]:
        wire = 'JEV_SNAPSHOT|{"schema":2,' + member.replace('BAD', number) + '}'
        with pytest.raises(ValueError) as error:
            parse_snapshot(wire, ObservationProfile(), schemas=(2,))
        assert str(error.value) == message
