"""Checkpoint JSON must be unambiguous before recovery selects a schema."""
import json

import pytest

from jev_factorio.background import BackgroundWorkLoop
from jev_factorio.input_controller import input_loop_type
from jev_factorio.memory import CampaignMemory, load_checkpoint, load_checkpoint_bytes


SESSION = 'session'
TARGET = 'rocket_launch'


@pytest.fixture
def saved(tmp_path):
    memory = CampaignMemory(SESSION, TARGET)
    memory.history = [{'kind': 'evidence', 'details': {'value': 1.5}}]
    path = tmp_path / 'checkpoint.json'
    memory.save(path)
    raw = path.read_bytes()
    assert CampaignMemory.from_bytes(raw, SESSION, TARGET).history == memory.history
    return path, raw


@pytest.mark.parametrize('old,new', [
    (b'"session_id": "session"', b'"session_id": "wrong", "session_id": "session"'),
    (b'"pending": null', b'"pending": {}, "pending": null'),
    (b'"attempt": null', b'"attempt": {}, "attempt": null'),
    (b'"value": 1.5', b'"value": 2, "value": 1.5'),
    (b'"value": 1.5', b'"value": 2, "\\u0076alue": 1.5'),
    (b'"value": 1.5', b'"value": 1e9999'),
    (b'"value": 1.5', b'"value": -1e9999'),
    (b'"value": 1.5', b'"value": NaN'),
    (b'"value": 1.5', b'"value": [1, {]'),
])
def test_reject_ambiguous_or_malformed_checkpoint_without_reset(saved, old, new):
    path, raw = saved
    assert raw.count(old) == 1
    damaged = raw.replace(old, new)
    path.write_bytes(damaged)
    for load in (
        lambda: CampaignMemory.from_bytes(damaged, SESSION, TARGET),
        lambda: load_checkpoint_bytes(damaged, SESSION, TARGET),
        lambda: CampaignMemory.load(path, SESSION, TARGET),
        lambda: load_checkpoint(path, SESSION, TARGET),
    ):
        with pytest.raises(ValueError):
            load()
        assert path.read_bytes() == damaged
    assert raw != damaged


@pytest.mark.parametrize('composed', [False, True])
def test_clean_checkpoint_round_trip(tmp_path, composed):
    memory_type = input_loop_type(BackgroundWorkLoop).memory_type if composed else CampaignMemory
    memory = memory_type(SESSION, TARGET, version=2 if composed else 1)
    memory.history = [{'kind': 'evidence', 'details': {'value': 1.5}}]
    path = tmp_path / 'checkpoint.json'
    memory.save(path)
    raw = path.read_bytes()
    if not composed:
        # Version 1 predates the attempt fields; preserve that legacy schema.
        data = json.loads(raw)
        data.pop('attempt')
        data.pop('attempt_outcomes')
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
    for loaded in (memory_type.from_bytes(raw, SESSION, TARGET),
                   load_checkpoint_bytes(raw, SESSION, TARGET),
                   memory_type.load(path, SESSION, TARGET),
                   load_checkpoint(path, SESSION, TARGET)):
        assert loaded.version == 2
        if composed:
            assert loaded.background_schema == memory.background_schema
            assert loaded.input_routes_schema == memory.input_routes_schema
        assert loaded.history == memory.history
    assert path.read_bytes() == raw


def test_invalid_bytes_rejected_before_selecting_type_or_constructing(saved, monkeypatch):
    import jev_factorio.memory as module

    _, raw = saved
    damaged = raw.replace(b'"pending": null', b'"pending": {}, "pending": null')
    monkeypatch.setattr(module, 'checkpoint_memory_type', lambda data: pytest.fail('selected type'))
    monkeypatch.setattr(CampaignMemory, '_from_data', lambda *args: pytest.fail('constructed state'))
    with pytest.raises(ValueError):
        load_checkpoint_bytes(damaged, SESSION, TARGET)
    with pytest.raises(ValueError):
        CampaignMemory.from_bytes(damaged, SESSION, TARGET)


def test_explicit_subclass_validation_is_preserved(saved):
    _, raw = saved

    class CheckedMemory(CampaignMemory):
        @classmethod
        def from_bytes(cls, capture, session_id, target):
            assert capture == raw
            raise ValueError('capture checked')

    with pytest.raises(ValueError, match='capture checked'):
        load_checkpoint_bytes(raw, SESSION, TARGET, memory_type=CheckedMemory)
