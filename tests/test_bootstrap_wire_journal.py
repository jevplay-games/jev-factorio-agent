"""Offline wire ambiguity and failure atomicity for bootstrap observations."""
from copy import deepcopy
import hashlib
import json

import pytest

from jev_factorio.backends.native_bootstrap_output import MARKER, decode, read_witness
from jev_factorio.bootstrap_output import MODULE, ROLE
from test_bootstrap_output_binding import snapshot


@pytest.fixture
def pinned(monkeypatch, tmp_path):
    witness = deepcopy(snapshot()._bootstrap_output_ownership_witness)
    path = tmp_path / 'witness.json'
    monkeypatch.setenv('JEV_NATIVE_BOOTSTRAP_OUTPUT_WITNESS', str(path))
    attachment = {'session_id': 'session', 'actor_unit': 2543,
                  'native_installation': {'assets': {MODULE: 'b' * 64}}}

    def pin(raw):
        if path.exists():
            path.chmod(0o600)
        path.write_bytes(raw.encode())
        path.chmod(0o400)
        monkeypatch.setenv('JEV_NATIVE_BOOTSTRAP_OUTPUT_WITNESS_SHA256',
                           hashlib.sha256(raw.encode()).hexdigest())
        return read_witness(attachment)
    return witness, pin


def sidecar(output, pending=False):
    return {'schema': 1, 'tick': 100, 'session_id': 'session', 'actor_unit': 2543,
            'output': output, 'native_pending': pending}


def result(registered=False):
    return {'tick': 100, 'session_id': 'session', 'actor_unit': 2543,
            'factory': {'entities': {ROLE: {}} if registered else {},
                        'bootstrap_output_pending': 'previous'}}


def reply(payload):
    # A fake command response retains raw JSON, including duplicate members.
    return 'other output\n' + MARKER + payload


@pytest.mark.parametrize('first,last', [('true', 'false'), ('false', 'true')])
def test_duplicate_pending_in_either_order_is_rejected_without_changes(first, last):
    row = snapshot().factory['bootstrap_output']
    row['native_pending'] = last == 'true'
    payload = json.dumps(sidecar(row, last == 'true'))
    payload = payload.replace('"native_pending": ' + last,
                              '"native_pending": ' + first + ', "native_pending": ' + last, 1)
    observation = result(True)
    before = deepcopy(observation)
    with pytest.raises(ValueError):
        decode(reply(payload), observation, {'modules': {MODULE: True}})
    assert observation == before


@pytest.mark.parametrize('member', ['"actor_unit": 999, ', '"native_pending": true, '])
def test_duplicate_outer_members_rejected(member):
    payload = json.dumps(sidecar(False))
    payload = payload.replace('{', '{' + member, 1)
    observation = result()
    before = deepcopy(observation)
    with pytest.raises(ValueError):
        decode(reply(payload), observation, {'modules': {MODULE: True}})
    assert observation == before


def test_duplicate_nested_endpoint_coordinate_rejected():
    payload = json.dumps(sidecar(snapshot().factory['bootstrap_output']))
    payload = payload.replace('"x": 49', '"x": 0, "x": 49', 1)
    observation = result(True)
    before = deepcopy(observation)
    with pytest.raises(ValueError):
        decode(reply(payload), observation, {'modules': {MODULE: True}})
    assert observation == before


@pytest.mark.parametrize('extra', ['1e9999', '[' * 127 + '0' + ']' * 127])
def test_invalid_nested_json_preserves_pending_flag(extra):
    row = deepcopy(snapshot().factory['bootstrap_output'])
    row['native_pending'] = True
    payload = json.dumps(sidecar(row, True))
    # The sidecar and output objects already consume two nesting levels.
    payload = payload.replace('"output": {', '"output": {"extra": ' + extra + ', ', 1)
    observation = result(True)
    before = deepcopy(observation)
    with pytest.raises(ValueError):
        decode(reply(payload), observation, {'modules': {MODULE: True}})
    assert observation == before


@pytest.mark.parametrize('outer,inner', [(True, False), (False, True)])
def test_inconsistent_pending_rejected_without_mutating_result(outer, inner):
    row = deepcopy(snapshot().factory['bootstrap_output'])
    row['native_pending'] = inner
    observation = result(True)
    before = deepcopy(observation)
    with pytest.raises(ValueError):
        decode(reply(json.dumps(sidecar(row, outer))), observation, {'modules': {MODULE: True}})
    assert observation == before


def test_unregistered_refusal_does_not_mutate_result():
    observation = result(True)
    before = deepcopy(observation)
    with pytest.raises(ValueError):
        decode(reply(json.dumps(sidecar(False, True))), observation, {'modules': {MODULE: True}})
    assert observation == before


@pytest.mark.parametrize('output', [None, [], {}, {'native_pending': 1}])
def test_invalid_rows_do_not_mutate_result(output):
    observation = result()
    before = deepcopy(observation)
    with pytest.raises(ValueError):
        decode(reply(json.dumps(sidecar(output, True))), observation, {'modules': {MODULE: True}})
    assert observation == before


def test_sidecar_marker_and_byte_budget():
    valid = reply(json.dumps(sidecar(False)))
    for raw in (valid + '\n' + valid, reply(' ' * 32769)):
        observation = result()
        before = deepcopy(observation)
        with pytest.raises(ValueError):
            decode(raw, observation, {'modules': {MODULE: True}})
        assert observation == before


@pytest.mark.parametrize('pending', [False, True])
def test_valid_pending_and_empty_inventory(pending):
    row = deepcopy(snapshot().factory['bootstrap_output'])
    row.update(native_pending=pending, output=[])
    observation = result(True)
    decoded = decode(reply(json.dumps(sidecar(row, pending))), observation, {'modules': {MODULE: True}})
    assert decoded['output'] == {}
    assert observation['factory']['bootstrap_output_pending'] is pending


def test_valid_unregistered_pending_and_disabled():
    observation = result()
    assert decode(reply(json.dumps(sidecar(False, True))), observation, {'modules': {MODULE: True}}) is None
    assert observation['factory']['bootstrap_output_pending'] is True
    assert decode('other output', result(), {'modules': {}}) is None
    with pytest.raises(ValueError):
        decode(reply(json.dumps(sidecar(False))), result(), {'modules': {}})
    with pytest.raises(ValueError):
        decode('other output', result(), {'modules': {MODULE: True}})


def test_pinned_witness_rejects_duplicate_actor_and_nested_coordinate(pinned):
    witness, pin = pinned
    raw = json.dumps(witness)
    assert pin(raw) == witness
    for bad in (raw.replace('"actor_unit": 2543', '"actor_unit": 999, "actor_unit": 2543'),
                raw.replace('"x": 49', '"x": 0, "x": 49', 1)):
        with pytest.raises(ValueError):
            pin(bad)


def test_pinned_witness_byte_budget(pinned):
    witness, pin = pinned
    with pytest.raises(ValueError):
        pin(json.dumps(witness) + ' ' * 16385)
