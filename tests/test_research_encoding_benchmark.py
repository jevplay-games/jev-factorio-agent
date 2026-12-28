import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from benchmarks import benchmark_research_encoding as bench


def test_minimum_fixture():
    report = bench.benchmark(20)
    assert report['all_artifact_bytes_equal']
    assert report['authoritative_sync_barriers_equal']
    reference, reused = (report['arms'][name] for name in ('reference_v1', 'reused_value_bytes'))
    assert reference['events'] == reused['events'] == 22
    assert reference['counts']['payload_serializations'] == 40
    assert reused['counts']['payload_serializations'] == 20
    assert reference['counts']['file_sync'] == reused['counts']['file_sync'] > 0
    assert reference['counts']['directory_sync'] == reused['counts']['directory_sync']


def test_verification_failures_restore_patches(monkeypatch):
    original = (bench.log._encode_event, bench.log.uuid.uuid4, json.dumps, os.fsync)
    def fail(path):
        assert json.dumps is original[2]
        assert os.fsync is original[3]
        raise ValueError('verification failed')
    monkeypatch.setattr(bench.log, 'verify_run', fail)
    with pytest.raises(ValueError, match='verification failed'):
        bench.benchmark(20)
    assert (bench.log._encode_event, bench.log.uuid.uuid4, json.dumps, os.fsync) == original


@pytest.mark.parametrize('bad_result', [
    {'complete': False, 'event_count': 22},
    {'complete': True, 'event_count': 21},
])
def test_invalid_verification_results_fail(monkeypatch, bad_result):
    monkeypatch.setattr(bench.log, 'verify_run', lambda path: bad_result)
    with pytest.raises((ValueError, RuntimeError)):
        bench.benchmark(20)


def test_mismatched_payload_counts_fail(monkeypatch):
    original = bench.reference
    def extra_encoding(event):
        if 'large_payload' in event['payload']:
            json.dumps(event['payload'])
        return original(event)
    monkeypatch.setattr(bench, 'reference', extra_encoding)
    with pytest.raises((ValueError, RuntimeError)):
        bench.benchmark(20)


@pytest.mark.parametrize('kind', ['file', 'directory'])
def test_mismatched_sync_counts_fail(monkeypatch, kind):
    if kind == 'directory' and os.name == 'nt':
        pytest.skip('directory fsync is unavailable on Windows')
    finish = bench.log.ResearchLog.finish
    def extra_sync(self, *args, **kwargs):
        if self.run_dir.name == 'reference_v1':
            path = self.run_dir if kind == 'directory' else self.run_dir / 'events.jsonl'
            fd = os.open(path, os.O_RDONLY if kind == 'directory' else os.O_RDWR)
            try:
                if kind == 'file':
                    # Exercise Windows' write-access requirement without changing the log.
                    os.write(fd, b'')
                os.fsync(fd)
            finally:
                os.close(fd)
        return finish(self, *args, **kwargs)
    monkeypatch.setattr(bench.log.ResearchLog, 'finish', extra_sync)
    with pytest.raises(RuntimeError, match='Matched writer sync counts differ'):
        bench.benchmark(20)


def test_different_artifacts_fail(monkeypatch):
    read_bytes = Path.read_bytes
    def changed(path):
        data = read_bytes(path)
        if path.parent.name == 'reused_value_bytes' and path.name == 'integrity.json':
            return data + b'changed'
        return data
    monkeypatch.setattr(Path, 'read_bytes', changed)
    with pytest.raises((ValueError, RuntimeError)):
        bench.benchmark(20)


def test_optimized_interpreter_still_verifies():
    code = """\
from benchmarks import benchmark_research_encoding as bench
bench.log.verify_run = lambda path: {'complete': False, 'event_count': 22}
try:
    bench.benchmark(20)
except (ValueError, RuntimeError):
    pass
else:
    raise SystemExit('invalid report escaped')
"""
    result = subprocess.run([sys.executable, '-O', '-c', code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
