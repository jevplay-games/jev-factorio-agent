"""Exact JSON value binding for archived provider wire bodies."""
import base64
import hashlib
import json

import pytest

from jev_factorio.async_decision_archive import AsyncDecisionArchive, AsyncDecisionArchiveError
from test_async_controller_checkpoint import _hash, _record


def _wire(record, wire):
    record["provider"]["wire_body_base64"] = base64.b64encode(wire).decode("ascii")
    record["provider"]["wire_body_sha256"] = hashlib.sha256(wire).hexdigest()


def _payload(record, value):
    provider = record["provider"]
    provider["payload"]["value"] = value
    provider["payload_json"] = json.dumps(provider["payload"], ensure_ascii=False,
                                          sort_keys=True, separators=(",", ":"))
    provider["payload_sha256"] = _hash(provider["payload"])
    provider["wal_request"]["provider_payload_sha256"] = provider["payload_sha256"]


def _body(value):
    return (b'{"state":{"tick":8},"model":"fixture",'
            b'"questions":{"choice":{}},"value":' + value + b'}')


@pytest.mark.parametrize(("payload", "wire_value"), [
    (True, b"1"), (1, b"true"), (False, b"0"),
    (1, b"1.0"), (1.0, b"1"), (0.0, b"-0.0"), (-0.0, b"0.0"),
    ([True, {"n": 1}], b'[1,{"n":1.0}]'),
])
def test_mismatched_values_cannot_be_stored_or_loaded(tmp_path, payload, wire_value):
    directory = tmp_path / "archive"
    archive = AsyncDecisionArchive(directory)
    record = _record()
    _payload(record, payload)
    _wire(record, _body(wire_value))
    with pytest.raises(AsyncDecisionArchiveError, match="wire payload"):
        archive.store(record)
    assert archive.records() == []
    valid_wire = json.dumps(record["provider"]["payload"], ensure_ascii=False).encode()
    _wire(record, valid_wire)
    pointer = archive.store(record)
    path = directory / (record["archive_id"] + ".json")
    original = path.read_bytes()
    _wire(record, _body(wire_value))
    with pytest.raises(AsyncDecisionArchiveError, match="wire payload"):
        archive.store(record)
    assert path.read_bytes() == original

    # Simulate a self-consistent but semantically inconsistent archived document.
    sealed = {**record, "record_sha256": _hash(record)}
    path.write_text(json.dumps(sealed), encoding="utf-8")
    pointer["archive_sha256"] = sealed["record_sha256"]
    with pytest.raises(AsyncDecisionArchiveError, match="wire payload"):
        AsyncDecisionArchive(directory).load(pointer)


@pytest.mark.parametrize("wire", [
    _body(b"NaN"), _body(b"Infinity"), _body(b"1e9999"),
    _body(b"9" * 5000), _body(b"[" * 1500 + b"0" + b"]" * 1500),
    _body(b"[" * 60 + b"0" + b"]" * 60),
    _body(b'"\\ud800"'),
    b'{"state":{},"state":{},"model":"fixture","questions":{"choice":{}}}',
])
def test_malformed_wire_is_never_published(tmp_path, wire):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    record = _record()
    _wire(record, wire)
    with pytest.raises(AsyncDecisionArchiveError):
        archive.store(record)
    assert list(archive.directory.glob("*.json")) == []
    assert archive.records() == []
    sealed = {**record, "record_sha256": _hash(record)}
    path = archive.directory / (record["archive_id"] + ".json")
    path.write_text(json.dumps(sealed), encoding="utf-8")
    path.chmod(0o600)
    with pytest.raises(AsyncDecisionArchiveError):
        archive.records()


def test_equivalent_wire_format_is_preserved_on_reload(tmp_path):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    record = _record()
    _payload(record, {"text": "café", "number": -0.0})
    wire = (b'{ "value": { "number": -0.0, "text": "caf\\u00e9" }, '
            b'"questions": {"choice": {}}, "model": "fixture", "state": {"tick": 8} }')
    _wire(record, wire)
    pointer = archive.store(record)
    loaded = AsyncDecisionArchive(archive.directory).load(pointer)
    assert base64.b64decode(loaded["provider"]["wire_body_base64"]) == wire
    assert loaded["provider"]["wire_body_sha256"] == hashlib.sha256(wire).hexdigest()
