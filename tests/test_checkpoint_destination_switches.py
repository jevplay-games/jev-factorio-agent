"""The composed checkpoint cache belongs to one destination at a time."""
import json
import os
import stat
from pathlib import Path

import pytest

import jev_factorio.checkpoint_io as checkpoint
from jev_factorio.background import BackgroundWorkLoop
from jev_factorio.input_controller import input_loop_type
from jev_factorio.outpost_controller import outpost_loop_type


@pytest.fixture
def composed_memory():
    memory_type = outpost_loop_type(input_loop_type(BackgroundWorkLoop)).memory_type
    return memory_type('session', 'rocket_launch')


@pytest.fixture
def syncs(monkeypatch):
    calls = []
    real_sync = os.fsync

    def sync(fd):
        calls.append('directory' if stat.S_ISDIR(os.fstat(fd).st_mode) else 'file')
        real_sync(fd)

    monkeypatch.setattr(checkpoint.os, 'fsync', sync)
    return calls


def canonical(memory):
    return json.dumps(checkpoint.checkpoint_data(memory), sort_keys=True,
                      allow_nan=False).encode('utf-8')


def assert_checkpoint(path, payload, memory_type):
    assert path.read_bytes() == payload
    loaded = memory_type.load(path, 'session', 'rocket_launch')
    assert canonical(loaded) == payload
    data = json.loads(payload)
    assert data['background_schema'] == 2
    assert data['input_routes_schema'] == 1
    assert data['outposts_schema'] == 1


def test_switching_destinations_writes_even_when_installed_bytes_match(
        tmp_path, composed_memory, syncs):
    first_dir = tmp_path / 'first'
    second_dir = tmp_path / 'second'
    first_dir.mkdir()
    second_dir.mkdir()
    first, second = first_dir / 'state.json', second_dir / 'state.json'
    memory = composed_memory
    original = canonical(memory)
    memory_type = type(memory)

    def save(path, status, expected_syncs):
        syncs.clear()
        memory.save(path)
        assert memory._checkpoint_metrics['status'] == status
        assert syncs == expected_syncs

    write = ['file', 'directory'] if os.name == 'posix' else ['file']
    save(first, 'written', write)
    assert_checkpoint(first, original, memory_type)
    save(first, 'unchanged', [])
    save(second, 'written', write)
    assert_checkpoint(first, original, memory_type)
    assert_checkpoint(second, original, memory_type)
    save(second, 'unchanged', [])
    assert_checkpoint(first, original, memory_type)
    assert_checkpoint(second, original, memory_type)

    memory.reason = 'changed authoritative reason'
    changed = canonical(memory)
    assert changed != original
    save(second, 'written', write)
    assert_checkpoint(first, original, memory_type)
    assert_checkpoint(second, changed, memory_type)
    save(second, 'unchanged', [])
    save(first, 'written', write)
    assert_checkpoint(first, changed, memory_type)
    assert_checkpoint(second, changed, memory_type)
    save(first, 'unchanged', [])
    assert_checkpoint(first, changed, memory_type)
    assert_checkpoint(second, changed, memory_type)


def test_failed_second_installation_clears_previous_destination_cache(
        tmp_path, composed_memory, syncs, monkeypatch):
    first_dir = tmp_path / 'first'
    second_dir = tmp_path / 'second'
    first_dir.mkdir()
    second_dir.mkdir()
    first, second = first_dir / 'state.json', second_dir / 'state.json'
    memory = composed_memory
    payload = canonical(memory)
    memory_type = type(memory)
    write = ['file', 'directory'] if os.name == 'posix' else ['file']

    memory.save(second)
    assert syncs == write
    assert_checkpoint(second, payload, memory_type)
    syncs.clear()
    memory.save(first)
    assert syncs == write
    assert_checkpoint(first, payload, memory_type)
    assert_checkpoint(second, payload, memory_type)
    syncs.clear()

    def fail_second(source, target):
        assert Path(target) == second
        assert_checkpoint(first, payload, memory_type)
        raise OSError('injected installation failure')

    with monkeypatch.context() as patch:
        patch.setattr(checkpoint.os, 'replace', fail_second)
        with pytest.raises(OSError, match='injected installation failure'):
            memory.save(second)
    assert syncs == ['file']
    assert memory._checkpoint_metrics['status'] == 'failed'
    assert memory._checkpoint_cache is None
    assert_checkpoint(first, payload, memory_type)
    assert_checkpoint(second, payload, memory_type)
    assert list(second_dir.iterdir()) == [second]

    syncs.clear()
    memory.save(second)
    assert memory._checkpoint_metrics['status'] == 'written'
    assert syncs == write
    assert_checkpoint(first, payload, memory_type)
    assert_checkpoint(second, payload, memory_type)
    syncs.clear()
    memory.save(second)
    assert memory._checkpoint_metrics['status'] == 'unchanged'
    assert syncs == []
    assert_checkpoint(first, payload, memory_type)
    assert_checkpoint(second, payload, memory_type)
