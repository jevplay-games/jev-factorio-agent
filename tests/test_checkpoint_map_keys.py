"""Checkpoint snapshots reject nested mapping keys JSON would coerce."""

import json
import os
from collections import OrderedDict

import pytest

from jev_factorio.memory import CampaignMemory


class StringKey(str):
    pass


@pytest.mark.parametrize('location', ['history', 'reservations'])
@pytest.mark.parametrize('cached', [False, True], ids=['initial', 'cached'])
def test_string_subclass_keys_save_and_reuse(tmp_path, location, cached):
    path = tmp_path / 'state.json'
    memory = CampaignMemory('session', 'rocket_launch')
    if location == 'history':
        mapping = {'name': 'value'}
        memory.history = [{'kind': 'checkpoint_test', 'details': mapping}]
    else:
        mapping = {'name': 1.0}
        memory.reservations = {'owner': mapping}
    if cached:
        memory.save(path)
        original = path.read_bytes()
    mapping[StringKey('name')] = mapping.pop('name')

    memory.save(path)
    assert memory._checkpoint_metrics['status'] == ('unchanged' if cached else 'written')
    payload = path.read_bytes()
    if cached:
        assert payload == original
    data = json.loads(payload)
    assert (data['history'][0]['details'] if location == 'history'
            else data['reservations']['owner']) == mapping
    restored = CampaignMemory.load(path, 'session', 'rocket_launch')
    assert restored.history == memory.history
    assert restored.reservations == memory.reservations

    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'unchanged'
    assert path.read_bytes() == payload


@pytest.mark.parametrize('key', [7, True, None], ids=['integer', 'boolean', 'null'])
@pytest.mark.parametrize('location', ['history', 'reservations'])
def test_invalid_nested_map_key_on_initial_write_is_rejected(tmp_path, location, key):
    path = tmp_path / 'state.json'
    memory = CampaignMemory('session', 'rocket_launch')
    if location == 'history':
        memory.history = [{'kind': 'checkpoint_test', 'details': {key: 'bad'}}]
    else:
        memory.reservations = {'owner': {key: 1.0}}

    with pytest.raises(TypeError, match='mapping keys must be strings'):
        memory.save(path)

    assert not path.exists()
    assert sorted(item.name for item in tmp_path.iterdir()) == []
    assert memory._checkpoint_cache is None
    assert memory._checkpoint_metrics['status'] == 'failed'

    if location == 'history':
        memory.history[0]['details'] = {'repaired': 'good'}
    else:
        memory.reservations['owner'] = {'repaired': 1.0}
    memory.save(path)
    durable = path.read_bytes()
    restored = CampaignMemory.load(path, 'session', 'rocket_launch')
    assert memory._checkpoint_metrics['status'] == 'written'
    assert memory._checkpoint_metrics['file_sync_calls'] == 1
    if os.name == 'posix':
        assert memory._checkpoint_metrics['directory_sync_calls'] == 1
    assert restored.history == memory.history
    assert restored.reservations == memory.reservations

    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'unchanged'
    assert memory._checkpoint_metrics['capture_calls'] == 0
    assert path.read_bytes() == durable


@pytest.mark.parametrize('key', [7, True, None], ids=['integer', 'boolean', 'null'])
@pytest.mark.parametrize('location', ['history', 'reservations'])
def test_invalid_nested_map_key_cannot_reuse_cached_json_bytes(tmp_path, location, key):
    path = tmp_path / 'state.json'
    memory = CampaignMemory('session', 'rocket_launch')
    json_key = 'true' if key is True else 'null' if key is None else str(key)
    if location == 'history':
        memory.history = [{'kind': 'checkpoint_test', 'details': {json_key: 'old'}}]
    else:
        memory.reservations = {'owner': {json_key: 1.0}}
    memory.save(path)
    original = path.read_bytes()

    if location == 'history':
        memory.history[0]['details'] = {key: 'old'}
    else:
        memory.reservations['owner'] = {key: 1.0}
    with pytest.raises(TypeError, match='mapping keys must be strings'):
        memory.save(path)

    assert path.read_bytes() == original
    assert memory._checkpoint_cache is None
    assert memory._checkpoint_metrics['status'] == 'failed'
    assert sorted(item.name for item in tmp_path.iterdir()) == ['state.json']

    if location == 'history':
        memory.history[0]['details'] = {'repaired': 'good'}
    else:
        memory.reservations['owner'] = {'repaired': 1.0}
    memory.save(path)
    durable = path.read_bytes()
    restored = CampaignMemory.load(path, 'session', 'rocket_launch')
    assert memory._checkpoint_metrics['status'] == 'written'
    assert memory._checkpoint_metrics['file_sync_calls'] == 1
    if os.name == 'posix':
        assert memory._checkpoint_metrics['directory_sync_calls'] == 1
    assert restored.history == memory.history
    assert restored.reservations == memory.reservations

    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'unchanged'
    assert memory._checkpoint_metrics['capture_calls'] == 0
    assert path.read_bytes() == durable


class HistoryList(list):
    pass


class HistoryTuple(tuple):
    pass


@pytest.mark.parametrize('details', [
    pytest.param(lambda key, value: OrderedDict([(key, value)]), id='ordered-dict'),
    pytest.param(lambda key, value: HistoryList([{key: value}]), id='list-subclass'),
    pytest.param(lambda key, value: HistoryTuple([{key: value}]), id='tuple-subclass'),
])
@pytest.mark.parametrize('cached, value', [
    pytest.param(False, 'new', id='initial'),
    pytest.param(True, 'old', id='equivalent'),
    pytest.param(True, 'new', id='changed'),
])
def test_invalid_map_key_in_container_subclass(tmp_path, details, cached, value):
    path = tmp_path / 'state.json'
    memory = CampaignMemory('session', 'rocket_launch')
    memory.history = [{'kind': 'checkpoint_test', 'details': details('7', 'old')}]
    if cached:
        memory.save(path)
        original = path.read_bytes()

    memory.history[0]['details'] = details(7, value)
    with pytest.raises(TypeError, match='mapping keys must be strings'):
        memory.save(path)

    assert memory._checkpoint_cache is None
    assert memory._checkpoint_metrics['status'] == 'failed'
    assert memory._checkpoint_metrics['serialization_calls'] == 0
    if cached:
        assert path.read_bytes() == original
    else:
        assert not path.exists()
