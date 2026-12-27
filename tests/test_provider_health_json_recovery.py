"""Malformed private provider state must fail closed before dispatch."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from jev_factorio.operational_safety import SafetyStateError, atomic_json
from jev_factorio.provider_health import ProviderCircuit


class Client:
    model = "test-model"
    base_url = "test-provider"

    def __init__(self):
        self.calls = 0

    def evaluate(self, state, questions):
        self.calls += 1
        return {}


@pytest.mark.parametrize("payload", [
    b'{"budget_limit":1,"budget_limit":8}',
    b'{"incident_id":"old","incident_id":null}',
    b'{"in_flight":{"attempts":3,"attempts":0}}',
    b'{"value":NaN}', b'{"value":Infinity}', b'{"value":-Infinity}',
    b'{"value":1e9999}', b'{"value":-1e9999}',
    b'{"value":', b'{"value":"\xff"}',
    b'{"value":' + b'[' * 20000 + b'0' + b']' * 20000 + b'}',
])
def test_invalid_state_is_preserved_and_prevents_provider_calls(tmp_path, payload):
    path = tmp_path / "provider.json"
    path.write_bytes(payload)
    client = Client()
    with pytest.raises(SafetyStateError, match="^Invalid safety state$"):
        ProviderCircuit(client, path).evaluate({}, {})
    assert client.calls == 0
    assert path.read_bytes() == payload
    assert list(tmp_path.iterdir()) == [path]


def test_actual_read_is_bounded_when_stat_is_stale(tmp_path, monkeypatch):
    path = tmp_path / "provider.json"
    payload = b'{}' + b' ' * (1048576 - 1)
    path.write_bytes(payload)
    original_stat = Path.stat

    def stale_stat(self, *args, **kwargs):
        if self == path and kwargs.get("follow_symlinks", True):
            return SimpleNamespace(st_size=0)
        return original_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stale_stat)
    client = Client()
    with pytest.raises(SafetyStateError, match="size bound"):
        ProviderCircuit(client, path).evaluate({}, {})
    assert client.calls == 0
    assert path.read_bytes() == payload


def test_absence_and_valid_atomic_state_survive_restart(tmp_path):
    path = tmp_path / "provider.json"
    client = Client()
    original = ProviderCircuit(client, path)
    assert not path.exists()
    atomic_json(path, original.state)
    before = path.read_bytes()
    restarted = ProviderCircuit(client, path)
    assert restarted.state == original.state
    assert path.read_bytes() == before
    assert client.calls == 0
