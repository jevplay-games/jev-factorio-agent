import json

import pytest

from jev_factorio.acceptance_io import load_json
from jev_factorio.complete_capture import checked_checkpoint


def nested(kind, count, leaf=None):
    value = leaf
    for i in range(count):
        if kind == 'array' or (kind == 'mixed' and i % 2 == 0):
            value = '[' + (value or '') + ']'
        else:
            value = '{' + ('"k":' + value if value is not None else '') + '}'
    return value


@pytest.mark.parametrize('kind', ['array', 'object', 'mixed'])
@pytest.mark.parametrize('as_bytes', [False, True])
def test_depth_boundary(kind, as_bytes):
    def wire(value):
        return value.encode() if as_bytes else value
    # Root is depth zero: an empty container at depth 64 is allowed.
    assert load_json(wire(nested(kind, 65))) is not None
    with pytest.raises(ValueError, match='^JSON nesting budget exceeded$'):
        load_json(wire(nested(kind, 66)))
    assert load_json(wire(nested(kind, 64, '0'))) is not None
    with pytest.raises(ValueError, match='^JSON nesting budget exceeded$'):
        load_json(wire(nested(kind, 65, '0')))


@pytest.mark.parametrize('kind', ['array', 'object', 'mixed'])
def test_thousands_of_containers_are_rejected_without_payload(kind):
    with pytest.raises(ValueError, match='^JSON nesting budget exceeded$'):
        load_json(nested(kind, 5000))


def test_strings_escapes_and_shallow_siblings():
    value = {'text': 'escaped quote: " and slash: \\ [[{{}}]]',
             'siblings': [[1], {'x': []}, [], {}]}
    assert load_json(json.dumps(value)) == value
    assert load_json(json.dumps(value).encode('utf-16')) == value
    assert load_json(json.dumps(value).encode('utf-32')) == value


def test_existing_validation_still_applies():
    for raw in ('{"x":1,"x":2}', '[NaN]', '[Infinity]', '[1e999]'):
        with pytest.raises(ValueError):
            load_json(raw)


def test_offline_checkpoint_reader_rejects_before_validation(monkeypatch):
    def forbidden(_):
        pytest.fail('checkpoint evidence reached validation')
    monkeypatch.setattr('jev_factorio.complete_capture.checkpoint_type', forbidden)
    raw = ('{"session_id":"private", "target":"private", "extra":' +
           nested('array', 3000) + '}').encode()
    with pytest.raises(ValueError, match='^JSON nesting budget exceeded$'):
        checked_checkpoint(raw)


def test_deep_input_is_rejected_before_decoder(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('deep input reached JSON decoder')
    monkeypatch.setattr('jev_factorio.acceptance_io.json.loads', forbidden)
    with pytest.raises(ValueError, match='^JSON nesting budget exceeded$'):
        load_json(nested('mixed', 5000))
