"""Failed checkpoint timings include work already attempted, without writes."""
import json
import os
import stat

import pytest

from jev_factorio import checkpoint_io
from jev_factorio.memory import CampaignMemory


class Clock:
    def __init__(self):
        self.now = 0
        self.fail_after = None

    def perf_counter_ns(self):
        if self.fail_after is not None:
            self.fail_after -= 1
            if self.fail_after == 0:
                self.fail_after = None
                raise RuntimeError('secondary clock failure')
        return self.now


@pytest.mark.parametrize('fault', ['compare', 'capture', 'encode'])
@pytest.mark.parametrize('secondary', [False, True])
def test_failure_times_and_recovery(tmp_path, monkeypatch, fault, secondary):
    path = tmp_path / 'checkpoint.json'
    memory = CampaignMemory('session', 'rocket_launch')
    memory.save(path)
    installed = path.read_bytes()
    memory.reason = 'changed'
    clock = Clock()
    primary = ValueError('primary phase failure')
    counts = {'compare': 0, 'capture': 0, 'encode': 0}
    originals = (checkpoint_io._same_memory, checkpoint_io.checkpoint_data,
                 checkpoint_io.json.dumps)

    def attempt(phase, elapsed, function, *args, **kwargs):
        counts[phase] += 1
        clock.now += elapsed
        if phase == fault:
            if secondary:
                # Capture/encode first close their own timer, then the inclusive
                # timer fails. Comparison has just its own timer to close.
                clock.fail_after = 1 if phase == 'compare' else 2
            raise primary
        return function(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(checkpoint_io, 'time', clock)
        patch.setattr(checkpoint_io, '_same_memory',
                      lambda *a: attempt('compare', 5, originals[0], *a))
        patch.setattr(checkpoint_io, 'checkpoint_data',
                      lambda *a: attempt('capture', 7, originals[1], *a))
        patch.setattr(checkpoint_io.json, 'dumps',
                      lambda *a, **kw: attempt('encode', 11, originals[2], *a, **kw))
        with pytest.raises(ValueError) as caught:
            memory.save(path)
    assert caught.value is primary
    metrics = memory._checkpoint_metrics
    assert metrics['status'] == 'failed'
    assert memory._checkpoint_cache is None
    assert path.read_bytes() == installed
    assert list(tmp_path.iterdir()) == [path]
    expected_counts = {
        'compare': {'compare': 1, 'capture': 0, 'encode': 0},
        'capture': {'compare': 1, 'capture': 1, 'encode': 0},
        'encode': {'compare': 1, 'capture': 1, 'encode': 1},
    }[fault]
    assert counts == expected_counts
    assert metrics['capture_calls'] == expected_counts['capture']
    assert metrics['serialization_calls'] == expected_counts['encode']
    assert metrics['compare_ns'] == (0 if secondary and fault == 'compare' else 5)
    assert metrics['capture_ns'] == (7 if fault != 'compare' else 0)
    assert metrics['json_encode_ns'] == (11 if fault == 'encode' else 0)
    assert metrics['serialize_ns'] == (0 if secondary or fault == 'compare'
                                      else 7 if fault == 'capture' else 18)
    assert metrics['total_ns'] == {'compare': 5, 'capture': 12, 'encode': 23}[fault]
    assert clock.fail_after is None
    assert metrics['bytes'] == 0
    assert metrics['file_sync_calls'] == metrics['directory_sync_calls'] == 0

    syncs = []
    real_fsync = os.fsync
    def sync(fd):
        syncs.append('directory' if stat.S_ISDIR(os.fstat(fd).st_mode) else 'file')
        real_fsync(fd)
    monkeypatch.setattr(checkpoint_io.os, 'fsync', sync)
    memory.save(path)
    assert memory._checkpoint_metrics['status'] == 'written'
    assert syncs == (['file', 'directory'] if os.name == 'posix' else ['file'])
    assert json.loads(path.read_bytes())['reason'] == 'changed'
    assert path.read_bytes() != installed
