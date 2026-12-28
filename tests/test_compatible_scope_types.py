"""Explicit scope values retain their JSON types across paid migrations."""
from copy import deepcopy
import hashlib
import json

import pytest

from jev_factorio import compatible_recovery as recovery
from jev_factorio.background import BackgroundMemory
from test_compatible_source_recovery import migrate, setup


def paid_scope(tmp_path, monkeypatch, shape):
    backend, original, path, authority = setup(tmp_path, monkeypatch)
    if shape != "modern":
        data = json.loads(path.read_bytes())
        data["background_schema"] = 2
        if shape == "legacy_absent":
            data.pop("background_step")
        else:
            data["background_step"] = None
        raw = json.dumps(data, separators=(",", ":")).encode()
        path.write_bytes(raw)
        memory = BackgroundMemory.from_bytes(raw, original.memory.session_id, original.memory.target)
        authority["checkpoint_sha256"] = hashlib.sha256(raw).hexdigest()
        authority["scope"] = recovery.scope(memory, include_background_step=False,
                                            include_step_in_state=shape != "legacy_absent")
    return backend, path, authority


@pytest.mark.parametrize("shape", ["modern", "legacy_absent", "legacy_null"])
def test_exact_paid_scope_migrates(shape, tmp_path, monkeypatch):
    backend, path, authority = paid_scope(tmp_path, monkeypatch, shape)
    before = deepcopy(authority["scope"])
    calls, observations = deepcopy(backend.calls), backend.observations
    result = migrate(path, authority)
    assert result.compatible_source_recoveries[-1]["scope"] == before
    assert result.compatible_source_recoveries[-1]["authorization_sha256"] == recovery.digest_json(authority)
    assert backend.calls == calls and backend.observations == observations


@pytest.mark.parametrize("shape", ["modern", "legacy_absent", "legacy_null"])
@pytest.mark.parametrize("field,keys,convert", [
    ("background_job", ("parameters", "batches"), float),
    ("background_job", ("actor", "player_index"), bool),
    ("background_attempt", ("started_tick",), float),
])
def test_paid_scope_rejects_equal_value_different_type(shape, field, keys, convert, tmp_path, monkeypatch):
    backend, path, authority = paid_scope(tmp_path, monkeypatch, shape)
    scope = authority["scope"]
    parent = scope[field]
    for key in keys[:-1]:
        parent = parent[key]
    old = parent[keys[-1]]
    parent[keys[-1]] = convert(old)
    assert parent[keys[-1]] == old and type(parent[keys[-1]]) is not type(old)
    before, calls, observations = path.read_bytes(), deepcopy(backend.calls), backend.observations
    digest = scope["state_sha256"]
    with monkeypatch.context() as patch:
        patch.setattr(BackgroundMemory, "save", lambda *args: pytest.fail("checkpoint replacement attempted"))
        with pytest.raises(ValueError, match="authorized checkpoint/owner/source scope"):
            migrate(path, authority)
    assert path.read_bytes() == before and scope["state_sha256"] == digest
    assert backend.calls == calls and backend.observations == observations
    restored = BackgroundMemory.from_bytes(before, authority["session_id"], authority["target"])
    assert restored.background_job == json.loads(before)["background_job"]
    assert restored.blocked_recovery == json.loads(before)["blocked_recovery"]
    assert restored.compatible_source_recoveries == []


def test_paid_step_rejects_equal_float_and_legacy_omission(tmp_path, monkeypatch):
    backend, path, authority = paid_scope(tmp_path, monkeypatch, "modern")
    before, calls, observations = path.read_bytes(), deepcopy(backend.calls), backend.observations
    authority["scope"]["background_step"]["parameters"]["batches"] = 10.0
    with pytest.raises(ValueError, match="authorized checkpoint/owner/source scope"):
        migrate(path, authority)
    memory = BackgroundMemory.from_bytes(before, authority["session_id"], authority["target"])
    authority["scope"] = recovery.scope(memory, include_background_step=False)
    with pytest.raises(ValueError, match="authorized checkpoint/owner/source scope"):
        migrate(path, authority)
    assert path.read_bytes() == before
    assert backend.calls == calls and backend.observations == observations
