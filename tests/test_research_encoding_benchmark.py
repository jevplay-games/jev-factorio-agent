import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import jev_factorio.research_log as log


spec = importlib.util.spec_from_file_location(
    "research_encoding_benchmark", Path(__file__).resolve().parents[1]
    / "benchmarks" / "benchmark_research_encoding.py"
)
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


def test_bounded_fixture_compares_all_writer_barriers():
    result = benchmark.benchmark(20)
    left, right = (result['arms'][name] for name in ('reference_v1', 'reused_value_bytes'))
    assert result['all_artifact_bytes_equal']
    assert result['authoritative_sync_barriers_equal']
    assert left['sync_barriers'] == right['sync_barriers']
    assert len(left['sync_barriers']['events']) == 20
    assert all(event == ['file'] for event in left['sync_barriers']['events'])
    assert left['counts']['payload_serializations'] == 40
    assert right['counts']['payload_serializations'] == 20


@pytest.mark.skipif(os.name == 'nt', reason='Windows only syncs files')
def test_extra_directory_barrier_with_same_file_count_is_rejected(monkeypatch):
    original = log._sync_directory

    def extra(path):
        original(path)
        if log._encode_event is benchmark.reference:
            original(path)

    monkeypatch.setattr(log, '_sync_directory', extra)
    with pytest.raises(RuntimeError, match='sync barriers'):
        benchmark.benchmark(20)


@pytest.mark.skipif(os.name == 'nt', reason='Windows only syncs files')
def test_reordered_setup_barriers_are_rejected(monkeypatch):
    original = log._write_document

    def reordered(path, value):
        if log._encode_event is not benchmark.reference or path.name != 'manifest.json':
            return original(path, value)
        sync_directory = log._sync_directory
        sync_directory(path.parent)
        with monkeypatch.context() as patch:
            patch.setattr(log, '_sync_directory', lambda path: None)
            return original(path, value)

    monkeypatch.setattr(log, '_write_document', reordered)
    with pytest.raises(RuntimeError, match='sync barriers'):
        benchmark.benchmark(20)


def test_verification_is_independent_and_failure_restores_patches(monkeypatch):
    encoder, uid, dumps, sync = log._encode_event, log.uuid.uuid4, json.dumps, os.fsync

    def failed(path):
        assert (log._encode_event, log.uuid.uuid4, json.dumps, os.fsync) == (encoder, uid, dumps, sync)
        return {'complete': False}

    monkeypatch.setattr(log, 'verify_run', failed)
    with pytest.raises(RuntimeError, match='verification'):
        benchmark.benchmark(20)
    assert (log._encode_event, log.uuid.uuid4, json.dumps, os.fsync) == (encoder, uid, dumps, sync)


def test_optimized_python_still_rejects_failed_verification():
    code = """
import runpy
m = runpy.run_path('benchmarks/benchmark_research_encoding.py')
m['benchmark'].__globals__['log'].verify_run = lambda path: {'complete': False}
try:
    m['benchmark'](20)
except RuntimeError:
    pass
else:
    raise SystemExit('verification was skipped')
"""
    subprocess.run([sys.executable, '-O', '-c', code], cwd=benchmark.ROOT, check=True)


def test_verification_activity_is_not_counted(monkeypatch):
    original = log.verify_run

    def verify(path):
        json.dumps({'large_payload': []})
        with (path / 'manifest.json').open('r+b') as stream:
            os.fsync(stream.fileno())
        return original(path)

    monkeypatch.setattr(log, 'verify_run', verify)
    result = benchmark.benchmark(20)
    for arm in result['arms'].values():
        recorded = arm['sync_barriers']['setup'] + arm['sync_barriers']['completion']
        recorded += [kind for event in arm['sync_barriers']['events'] for kind in event]
        assert arm['counts']['file_sync'] == recorded.count('file')
        assert arm['counts']['directory_sync'] == recorded.count('directory')
    assert result['arms']['reference_v1']['counts']['payload_serializations'] == 40


def test_mismatched_artifact_bytes_are_rejected(monkeypatch):
    original = Path.read_bytes

    def altered(path):
        data = original(path)
        if path.parent.name == 'reused_value_bytes' and path.name == 'integrity.json':
            return data + b'changed'
        return data

    monkeypatch.setattr(Path, 'read_bytes', altered)
    with pytest.raises(RuntimeError, match='Artifact bytes'):
        benchmark.benchmark(20)


def test_writer_failure_restores_patches(monkeypatch):
    encoder, uid, dumps, sync = log._encode_event, log.uuid.uuid4, json.dumps, os.fsync
    def fail(*args, **kwargs):
        raise OSError('writer failed')
    monkeypatch.setattr(log.ResearchLog, 'emit', fail)
    with pytest.raises(OSError, match='writer failed'):
        benchmark.benchmark(20)
    assert (log._encode_event, log.uuid.uuid4, json.dumps, os.fsync) == (encoder, uid, dumps, sync)


@pytest.mark.parametrize('file_only', [False, True])
def test_event_boundaries_are_compared_individually(monkeypatch, file_only):
    if file_only:
        monkeypatch.setattr(log, '_sync_directory', lambda path: None)
    original = log.ResearchLog.emit
    indexes = {'reference': 0, 'reused': 0}

    def shifted(self, *args, **kwargs):
        arm = 'reference' if log._encode_event is benchmark.reference else 'reused'
        index = indexes[arm]
        indexes[arm] += 1
        result = original(self, *args, **kwargs)
        if index == (0 if arm == 'reference' else 1):
            os.fsync(self._stream.fileno())
        return result

    monkeypatch.setattr(log.ResearchLog, 'emit', shifted)
    with pytest.raises(RuntimeError, match='sync barriers'):
        benchmark.benchmark(20)


@pytest.mark.parametrize('mode', ['bytes', 'barriers', 'file_only_barriers'])
def test_optimized_python_still_compares_bytes_and_barriers(mode):
    code = """
import os, runpy, sys
from pathlib import Path
m = runpy.run_path('benchmarks/benchmark_research_encoding.py')
log = m['benchmark'].__globals__['log']
if sys.argv[1] == 'bytes':
    original = Path.read_bytes
    def altered(path):
        data = original(path)
        return data + b'changed' if path.parent.name == 'reused_value_bytes' and path.name == 'integrity.json' else data
    Path.read_bytes = altered
else:
    if sys.argv[1] == 'file_only_barriers':
        log._sync_directory = lambda path: None
    original = log._write_durable
    def extra(stream, data):
        original(stream, data)
        if log._encode_event is m['reference']:
            os.fsync(stream.fileno())
    log._write_durable = extra
try:
    m['benchmark'](20)
except RuntimeError as exc:
    expected = 'Artifact bytes' if sys.argv[1] == 'bytes' else 'sync barriers'
    if expected not in str(exc):
        raise
else:
    raise SystemExit('comparison was skipped')
"""
    subprocess.run([sys.executable, '-O', '-c', code, mode], cwd=benchmark.ROOT, check=True)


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


def test_matching_barriers_still_require_file_syncs(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(benchmark, 'stat', SimpleNamespace(S_ISDIR=lambda mode: True))
    with pytest.raises(RuntimeError, match='file sync is absent'):
        benchmark.benchmark(20)
