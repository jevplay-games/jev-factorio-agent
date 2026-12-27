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
