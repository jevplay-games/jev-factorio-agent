"""Ordinary native observations bind factory data to the preceding player read."""
import json
import sys
from copy import deepcopy
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace

import pytest

from jev_factorio.backends.native_factory import NativeFactory
from jev_factorio.state import GameSnapshot


@dataclass
class Position:
    x: float
    y: float


@pytest.fixture
def observer(monkeypatch):
    fle = ModuleType("fle")
    env = ModuleType("fle.env")
    env.Position = Position
    env.Resource = SimpleNamespace(Water="water", CrudeOil="oil")
    fle.env = env
    monkeypatch.setitem(sys.modules, "fle", fle)
    monkeypatch.setitem(sys.modules, "fle.env", env)
    calls = []
    replies = {}

    def discover(*args):
        calls.append(args)
        return replies.get(args[1], {})

    backend = SimpleNamespace(
        _drill=None, _resources={"coal": Position(8, 8)},
        _fair=SimpleNamespace(call=discover),
        _tools=SimpleNamespace(nearest=lambda resource: Position(2, 3)),
    )
    native = NativeFactory.__new__(NativeFactory)
    native.backend = backend
    native.catalog = SimpleNamespace(version="test")
    envelope = {"tick": 10, "entities": {}, "researched": [],
                "rockets_launched": 0, "rocket_baseline": 0,
                "acceptance_runtime": {"session_id": "session", "surface_index": 1}}
    monkeypatch.setattr(native, "command", lambda script: json.dumps(envelope))
    return native, envelope, replies, calls


def state():
    return GameSnapshot(tick=10, session_id="session", player_position=(0, 0),
                        factory={"old": True}, nearby_resources={"coal": 7})


@pytest.mark.parametrize("tick", [True, False, -1, 9, 1.5, "10", None])
def test_invalid_factory_tick_has_no_effect(observer, tick):
    native, envelope, _, calls = observer
    envelope["tick"] = tick
    snapshot = state()
    before, resources = deepcopy(snapshot), deepcopy(native.backend._resources)
    with pytest.raises(ValueError):
        native.observe(snapshot)
    assert snapshot == before
    assert native.backend._resources == resources
    assert calls == []


@pytest.mark.parametrize("runtime", [None, [], {}, {"session_id": "other", "surface_index": 1},
                                     {"session_id": "", "surface_index": 1},
                                     {"session_id": "session", "surface_index": True},
                                     {"session_id": "session", "surface_index": 0}])
def test_invalid_runtime_has_no_effect(observer, runtime):
    native, envelope, _, calls = observer
    envelope["acceptance_runtime"] = runtime
    snapshot = state()
    before, resources = deepcopy(snapshot), deepcopy(native.backend._resources)
    with pytest.raises(ValueError):
        native.observe(snapshot)
    assert snapshot == before
    assert native.backend._resources == resources
    assert calls == []


@pytest.mark.parametrize("tick", [10, 11])
def test_valid_ticks_and_foreign_target_then_valid_observation(observer, tick):
    native, envelope, replies, calls = observer
    envelope["tick"] = tick
    replies["coal"] = {"name": "coal", "surface_index": 2, "position": {"x": 3, "y": 4}}
    snapshot = native.observe(state())
    assert snapshot.tick == tick
    assert "coal" not in native.backend._resources
    assert "coal" not in snapshot.nearby_resources
    assert "coal" not in snapshot.factory.get("fair_resource_targets", {})
    assert len(calls) == 5
    replies["coal"]["surface_index"] = 1
    envelope["tick"] = tick + 1
    snapshot = native.observe(snapshot)
    assert snapshot.tick == tick + 1
    assert native.backend._resources["coal"] == Position(3, 4)
    assert snapshot.nearby_resources["coal"] == 5
    assert snapshot.factory["fair_resource_targets"]["coal"]["surface_index"] == 1
    assert len(calls) == 10


def test_legacy_response_without_runtime(observer):
    native, envelope, replies, calls = observer
    del envelope["acceptance_runtime"]
    replies["coal"] = {"name": "coal", "surface_index": 2, "position": {"x": 3, "y": 4}}
    snapshot = native.observe(state())
    assert snapshot.tick == 10
    assert snapshot.factory["fair_resource_targets"]["coal"]["surface_index"] == 2
    assert len(calls) == 5


def test_rejected_observation_does_not_poison_next_read(observer):
    native, envelope, replies, calls = observer
    snapshot = state()
    envelope["tick"] = 9
    with pytest.raises(ValueError):
        native.observe(snapshot)
    assert calls == []
    envelope["tick"] = 11
    replies["wood"] = {"name": "tree-01", "surface_index": 1,
                       "position": {"x": 3, "y": 4}}
    result = native.observe(snapshot)
    assert result.tick == 11
    assert result.nearby_resources["wood"] == 5
    assert len(calls) == 5
