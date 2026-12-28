import os

import pytest

from benchmarks import benchmark_checkpoint_capture as benchmark
from jev_factorio.memory import CampaignMemory
import jev_factorio.checkpoint_io as checkpoint


def _inject_file_sync(path):
    with path.open('r+b') as stream:
        # Windows requires a writable handle for fsync.
        assert stream.writable()
        checkpoint.os.fsync(stream.fileno())


def test_injected_sync_preserves_checkpoint(tmp_path):
    path = tmp_path / 'checkpoint.json'
    path.write_bytes(b'{}')
    _inject_file_sync(path)
    assert path.read_bytes() == b'{}'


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
    originals = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint.os.replace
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
                _inject_file_sync(path)

    monkeypatch.setattr(CampaignMemory, 'save', faulty)
    message = 'Observed file_sync_calls disagree at sample 1' if fault == 'extra_sync' else None
    with pytest.raises(RuntimeError, match=message):
        benchmark.run(23)
    assert (checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint.os.replace) == originals


def test_restores_instrumentation_on_save_failure(monkeypatch):
    originals = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint.os.replace

    def fail(self, path):
        raise OSError('injected failure')

    monkeypatch.setattr(CampaignMemory, 'save', fail)
    with pytest.raises(OSError, match='injected failure'):
        benchmark.run(10)
    assert (checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint.os.replace) == originals


@pytest.mark.skipif(os.name != 'posix', reason='directory sync is POSIX-only')
def test_rejects_file_sync_in_place_of_directory_sync(monkeypatch):
    originals = checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint.os.replace

    def wrong_sync(directory, metrics, *, parent_entry=False):
        assert not parent_entry
        metrics['directory_sync_calls'] += 1
        _inject_file_sync(directory / 'checkpoint.json')

    monkeypatch.setattr(checkpoint, '_directory_sync', wrong_sync)
    with pytest.raises(RuntimeError, match='Observed .*sync_calls disagree at sample 0'):
        benchmark.run(10)
    assert (checkpoint.asdict, checkpoint.json.dumps, checkpoint.os.fsync, checkpoint.os.replace) == originals


@pytest.mark.parametrize(('sample', 'fault', 'evidence'), [
    (20, 'replace', 'replacements'),
    (20, 'bound_replace', 'stamp'),
    (20, 'touch', 'stamp'),
    (22, 'replace', 'replacements'),
    (22, 'bound_replace', 'stamp'),
    (22, 'touch', 'stamp'),
])
def test_rejects_silent_checkpoint_changes(monkeypatch, sample, fault, evidence):
    save = CampaignMemory.save
    replace = os.replace
    index = -1

    def faulty(self, path):
        nonlocal index
        index += 1
        save(self, path)
        if index != sample:
            return
        info = path.stat()
        if fault == 'touch':
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 5_000_000_000))
        else:
            sibling = path.with_suffix('.copy')
            sibling.write_bytes(path.read_bytes())
            os.utime(sibling, ns=(info.st_atime_ns, info.st_mtime_ns))
            # A previously bound reference bypasses the benchmark's wrapper.
            install = replace if fault == 'bound_replace' else os.replace
            install(sibling, path)

    monkeypatch.setattr(CampaignMemory, 'save', faulty)
    with pytest.raises(RuntimeError, match=f'{evidence} .*at sample {sample}$'):
        benchmark.run(sample + 1)
    assert os.replace is replace
