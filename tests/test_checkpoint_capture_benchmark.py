import os

import pytest

from benchmarks import benchmark_checkpoint_capture as benchmark
from jev_factorio.memory import CampaignMemory
import jev_factorio.checkpoint_io as checkpoint


@pytest.mark.parametrize(('samples', 'writes'), [(10, 1), (23, 3)])
def test_workload_counts(samples, writes):
    report = benchmark.run(samples)
    counts = report['counts']
    assert counts['written'] == writes
    assert counts['unchanged'] == samples - writes
    assert counts['capture_calls'] == counts['serialization_calls'] == writes
    assert counts['fsync_calls'] == writes * (2 if os.name == 'posix' else 1)


@pytest.mark.parametrize('fault', ['wrong_intermediate', 'missed_write', 'repeat_write', 'counter',
                                   'extra_capture', 'extra_encoding', 'extra_sync'])
def test_rejects_invalid_evidence_and_restores_instrumentation(monkeypatch, fault):
    save = CampaignMemory.save
    originals = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync
    calls = 0

    def faulty(self, path):
        nonlocal calls
        calls += 1
        if fault == 'missed_write' and calls == 11:
            self._checkpoint_metrics = dict(self._checkpoint_metrics, status='written')
            return
        if fault == 'repeat_write' and calls == 2:
            self._checkpoint_cache = None
        save(self, path)
        if fault == 'wrong_intermediate' and calls == 11:
            path.write_bytes(b'wrong')
        if calls == 2:
            if fault == 'counter':
                self._checkpoint_metrics['capture_calls'] = 1
            elif fault == 'extra_capture':
                checkpoint.asdict(self)
            elif fault == 'extra_encoding':
                checkpoint.json.dumps({})
            elif fault == 'extra_sync':
                with path.open('rb') as stream:
                    checkpoint.os.fsync(stream.fileno())

    monkeypatch.setattr(CampaignMemory, 'save', faulty)
    with pytest.raises((ValueError, RuntimeError, AssertionError)):
        benchmark.run(23)
    assert (checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync) == originals


def test_restores_instrumentation_on_save_failure(monkeypatch):
    originals = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync

    def fail(self, path):
        raise OSError('injected failure')

    monkeypatch.setattr(CampaignMemory, 'save', fail)
    with pytest.raises(OSError, match='injected failure'):
        benchmark.run(10)
    assert (checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync) == originals


@pytest.mark.skipif(os.name != 'posix', reason='directory sync is POSIX-only')
def test_rejects_file_sync_in_place_of_directory_sync(monkeypatch):
    originals = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync

    def wrong_sync(directory, metrics, *, parent_entry=False):
        assert not parent_entry
        metrics['directory_sync_calls'] += 1
        with (directory / 'checkpoint.json').open('rb') as stream:
            checkpoint.os.fsync(stream.fileno())

    monkeypatch.setattr(checkpoint, '_directory_sync', wrong_sync)
    with pytest.raises(RuntimeError, match='Observed .*sync_calls disagree at sample 0'):
        benchmark.run(10)
    assert (checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync) == originals
