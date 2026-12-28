"""Equivalent JSON shapes refresh only successfully validated captures."""
import json
import os

import pytest

import jev_factorio.checkpoint_io as checkpoint
from jev_factorio.memory import CampaignMemory


@pytest.fixture
def calls(monkeypatch):
    counts = {'capture': 0, 'serialize': 0}
    original_capture = checkpoint.checkpoint_data
    original_dumps = checkpoint.json.dumps

    def capture(memory):
        counts['capture'] += 1
        return original_capture(memory)

    def dumps(*args, **kwargs):
        counts['serialize'] += 1
        return original_dumps(*args, **kwargs)

    monkeypatch.setattr(checkpoint, 'checkpoint_data', capture)
    monkeypatch.setattr(checkpoint.json, 'dumps', dumps)
    return counts


@pytest.mark.parametrize('before,after', [(list, tuple), (tuple, list)])
def test_equivalent_shapes_refresh_detached_capture_and_preserve_durability(
        tmp_path, calls, before, after):
    path = tmp_path / 'state.json'
    memory = CampaignMemory('fixture', 'rocket_launch')
    memory.pending = {'nested': {'values': before([{'count': 1}])}}
    memory.save(path)
    payload = path.read_bytes()
    stamp = checkpoint._stamp(path)

    memory.pending['nested']['values'] = after([{'count': 1}])
    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'unchanged'
    assert calls == {'capture': 2, 'serialize': 2}
    assert path.read_bytes() == payload and checkpoint._stamp(path) == stamp
    assert memory._checkpoint_metrics['file_sync_calls'] == 0
    assert memory._checkpoint_metrics['directory_sync_calls'] == 0

    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'unchanged'
    assert memory._checkpoint_metrics['capture_calls'] == 0
    assert memory._checkpoint_metrics['serialization_calls'] == 0
    assert calls == {'capture': 2, 'serialize': 2}

    memory.pending['nested']['values'][0]['count'] = 2
    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'written'
    assert memory._checkpoint_metrics['file_sync_calls'] == 1
    if os.name == 'posix':
        assert memory._checkpoint_metrics['directory_sync_calls'] == 1
    assert json.loads(path.read_bytes())['pending']['nested']['values'][0]['count'] == 2
    assert calls == {'capture': 3, 'serialize': 3}


@pytest.mark.parametrize('before,after', [(list, tuple), (tuple, list)])
def test_external_replacement_prevents_equivalent_shape_reuse(tmp_path, calls, before, after):
    path = tmp_path / 'state.json'
    memory = CampaignMemory('fixture', 'rocket_launch')
    memory.pending = {'values': before([1, 2])}
    memory.save(path)
    expected = path.read_bytes()
    memory.pending['values'] = after([1, 2])
    replacement = tmp_path / 'replacement'
    replacement.write_bytes(expected)
    os.replace(replacement, path)

    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'written'
    assert memory._checkpoint_metrics['file_sync_calls'] == 1
    if os.name == 'posix':
        assert memory._checkpoint_metrics['directory_sync_calls'] == 1
    assert path.read_bytes() == expected
    assert calls == {'capture': 2, 'serialize': 2}


@pytest.mark.parametrize('before,after', [(list, tuple), (tuple, list)])
def test_failed_encoding_cannot_prime_equivalent_capture(tmp_path, monkeypatch, calls, before, after):
    path = tmp_path / 'state.json'
    memory = CampaignMemory('fixture', 'rocket_launch')
    memory.pending = {'values': before([1, 2])}
    memory.save(path)
    expected = path.read_bytes()
    memory.pending['values'] = after([1, 2])
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise ValueError('injected encoding failure')
        patch.setattr(checkpoint.json, 'dumps', fail)
        with pytest.raises(ValueError, match='injected encoding failure'):
            memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'failed'
    assert memory._checkpoint_cache is None
    assert path.read_bytes() == expected

    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'written'
    assert memory._checkpoint_metrics['file_sync_calls'] == 1
    assert calls == {'capture': 3, 'serialize': 2}
    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'unchanged'
    assert calls == {'capture': 3, 'serialize': 2}
