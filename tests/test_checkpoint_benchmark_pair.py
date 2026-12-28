"""The paired fixture compares equivalent durable checkpoint transitions."""
from pathlib import Path
import os

import pytest

from benchmarks import benchmark_checkpoint_capture as benchmark
import jev_factorio.checkpoint_io as checkpoint


@pytest.mark.parametrize('skip_directory_sync', [False, True])
def test_paired_repeats_and_changed_ticks_keep_durable_writes(monkeypatch, skip_directory_sync):
    if skip_directory_sync:
        monkeypatch.setattr(checkpoint, '_directory_sync', lambda *args, **kwargs: None)
        if os.name == 'posix':
            with pytest.raises(RuntimeError, match='directory_sync_calls'):
                benchmark.run(30)
            return
    result = benchmark.run(30)
    reference = result['arms']['reference']
    reuse = result['arms']['reuse']
    assert result['all_checkpoint_bytes_equal'] is True
    directory_syncs = 3 if os.name == 'posix' and not skip_directory_sync else 0
    for arm in (reference, reuse):
        counts = arm['counts']
        assert counts['written'] == 3
        assert counts['unchanged'] == 27
        assert counts['file_sync_calls'] == 3
        assert counts['directory_sync_calls'] == directory_syncs
        assert counts['fsync_calls'] == 3 + directory_syncs
        assert counts['verification_read_calls'] == 3
        assert arm['wall']['count'] == arm['process_cpu']['count'] == 30
    assert reference['counts']['capture_calls'] == reference['counts']['serialization_calls'] == 30
    assert reuse['counts']['capture_calls'] == reuse['counts']['serialization_calls'] == 3
    assert reference['counts']['bytes_written'] == reuse['counts']['bytes_written'] > 0
    assert reference['final_checkpoint_sha256'] == reuse['final_checkpoint_sha256']


def test_instrumentation_restored_on_save_failure(monkeypatch):
    originals = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint._same_memory
    def fail(value):
        raise RuntimeError('capture failed')
    monkeypatch.setattr(checkpoint, 'asdict', fail)
    with pytest.raises(RuntimeError, match='capture failed'):
        benchmark.run(10)
    assert (checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint._same_memory) == (fail, *originals[1:])


def test_mismatch_is_detected_and_instrumentation_restored(monkeypatch):
    originals = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint._same_memory
    read = Path.read_bytes
    def corrupt(path):
        data = read(path)
        return data + b'!' if path.parent.name == 'reference' else data
    monkeypatch.setattr(Path, 'read_bytes', corrupt)
    with pytest.raises(AssertionError, match='checkpoint bytes differ'):
        benchmark.run(10)
    assert (checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint._same_memory) == originals


def test_sync_failure_restores_instrumentation(monkeypatch):
    original_capture, original_dumps = checkpoint.asdict, checkpoint.json.dumps
    original_compare = checkpoint._same_memory
    def fail_sync(fd):
        raise OSError('sync failed')
    monkeypatch.setattr(checkpoint.os, 'fsync', fail_sync)
    with pytest.raises(OSError, match='sync failed'):
        benchmark.run(10)
    assert checkpoint.asdict is original_capture
    assert checkpoint.json.dumps is original_dumps
    assert checkpoint.os.fsync is fail_sync
    assert checkpoint._same_memory is original_compare
