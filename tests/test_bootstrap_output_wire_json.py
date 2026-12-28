"""Raw JSON validation on the single-command bootstrap observation path."""
from copy import deepcopy
import hashlib

import pytest

from jev_factorio.bootstrap_output import binding
from jev_factorio.observation import profile_backend
from test_bootstrap_output_atomic import prepared


def pin(monkeypatch, tmp_path, raw):
    path = tmp_path / 'ownership.json'
    path.chmod(0o600)
    path.write_bytes(raw.encode())
    path.chmod(0o400)
    monkeypatch.setenv('JEV_NATIVE_BOOTSTRAP_OUTPUT_WITNESS_SHA256',
                       hashlib.sha256(raw.encode()).hexdigest())


def duplicate(text, original, prefix):
    assert original in text
    return text.replace(original, prefix + ', ' + original, 1)


@pytest.mark.parametrize('location,original,prefix', [
    ('sidecar', '"native_pending": false', '"native_pending": true'),
    ('sidecar', '"chest_unit": 2545', '"chest_unit": 999'),
    ('sidecar', '"count": 17', '"count": 999'),
    ('sidecar', '"count": 17', '"\\u0063ount": 999'),
    ('witness', '"chest_unit": 2545', '"chest_unit": 999'),
    ('witness', '"x": 49', '"x": 999'),
])
def test_duplicate_wire_fields_fail_without_publication_and_recover(
        monkeypatch, tmp_path, location, original, prefix):
    backend, native, payload, calls = prepared(monkeypatch, tmp_path)
    state = backend.observe()
    before = deepcopy(state.__dict__)
    cache = (native._coherent_tick, native._coherent_identity,
             native._coherent_drill, backend._bootstrap_output_pending,
             deepcopy(backend._resources), backend._drill)
    client = backend._instance.rcon_client
    send = client.send_command
    witness = (tmp_path / 'ownership.json').read_text()
    if location == 'sidecar':
        def bad_send(command):
            response = send(command)
            return duplicate(response, original, prefix)
        client.send_command = bad_send
    else:
        pin(monkeypatch, tmp_path, duplicate(witness, original, prefix))
    with pytest.raises(ValueError), profile_backend(backend):
        backend._factory.observe(state)
    assert len(calls) == 2
    assert state.__dict__ == before
    assert (native._coherent_tick, native._coherent_identity,
            native._coherent_drill, backend._bootstrap_output_pending,
            backend._resources, backend._drill) == cache
    client.send_command = send
    if location == 'witness':
        pin(monkeypatch, tmp_path, witness)
    with profile_backend(backend):
        backend._factory.observe(state)
    assert len(calls) == 3
    assert binding(state)['capacity']['count'] == 17
    assert state.factory['bootstrap_output_pending'] is False


@pytest.mark.parametrize('location', ['sidecar', 'witness'])
@pytest.mark.parametrize('invalid', ['NaN', 'Infinity', '-Infinity', '1e9999', '-1e9999',
                                    '[' * 1200 + '0' + ']' * 1200])
def test_nonfinite_and_excessive_nesting_fail_as_validation_errors(
        monkeypatch, tmp_path, location, invalid):
    backend, native, payload, calls = prepared(monkeypatch, tmp_path)
    state = backend.observe()
    before = deepcopy(state.__dict__)
    client = backend._instance.rcon_client
    send = client.send_command
    witness = (tmp_path / 'ownership.json').read_text()
    if location == 'sidecar':
        def bad_send(command):
            response = send(command)
            # An ignored nested extension must still be valid JSON.
            return response.replace('"capacity": {', '"extra": ' + invalid + ', "capacity": {')
        client.send_command = bad_send
    else:
        # Place the invalid value inside a known field; preserve the exact local pin.
        pin(monkeypatch, tmp_path, witness.replace('"x": 49', '"x": ' + invalid))
    with pytest.raises(ValueError), profile_backend(backend):
        backend._factory.observe(state)
    assert len(calls) == 2 and state.__dict__ == before
    assert native._coherent_tick == 10 and backend._bootstrap_output_pending is False
    client.send_command = send
    if location == 'witness':
        pin(monkeypatch, tmp_path, witness)
    with profile_backend(backend):
        backend._factory.observe(state)
    assert len(calls) == 3 and binding(state) is not None
