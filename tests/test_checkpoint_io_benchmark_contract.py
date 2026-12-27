"""The synthetic benchmark must reject misleading measurements."""
import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest


spec = importlib.util.spec_from_file_location(
    'checkpoint_io_benchmark', Path(__file__).resolve().parents[1] / 'scripts/benchmark_checkpoint_io.py')
benchmark_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark_module)


def memory_type(monkeypatch):
    cls = benchmark_module.outpost_loop_type(
        benchmark_module.input_loop_type(benchmark_module.BackgroundWorkLoop)).memory_type
    monkeypatch.setattr(benchmark_module, 'outpost_loop_type',
                        lambda _: SimpleNamespace(memory_type=cls))
    return cls


@pytest.mark.parametrize('repeats', [1, 4])
def test_valid_report(repeats):
    check_valid_report(repeats)


@pytest.mark.skipif(os.name != 'posix', reason='Native reports already omit directory syncs')
def test_file_only_report(monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(os, 'name', 'nonposix')
        check_valid_report(4)


def check_valid_report(repeats):
    report = benchmark_module.benchmark(repeats)
    assert report['synthetic_only'] is True
    repeated, changed = report['cases']
    for case, is_changed, count in [(repeated, False, 1), (changed, True, repeats)]:
        assert case['changed_every_save'] is is_changed
        assert case['save_calls'] == repeats
        directory_count = count if os.name == 'posix' else 0
        assert case['fsync_calls'] == {'file': count, 'directory': directory_count}
        assert case['elapsed_ns'] > 0
        assert case['checkpoint_bytes'] > 0
        assert len(case['final_sha256']) == 64


@pytest.mark.parametrize('value', [0, -1, 10001, True, 1.5])
def test_invalid_repeats(value):
    with pytest.raises(ValueError):
        benchmark_module.benchmark(value)


def test_dropped_changed_write_is_rejected(monkeypatch):
    cls = memory_type(monkeypatch)
    save = cls.save
    def drop(self, path):
        if self.last_tick == 1:
            return
        return save(self, path)
    monkeypatch.setattr(cls, 'save', drop)
    original = os.fsync
    with pytest.raises(ValueError, match='sync'):
        benchmark_module.benchmark(3)
    assert os.fsync is original


def test_barriers_shifted_between_saves_are_rejected(monkeypatch):
    cls = memory_type(monkeypatch)
    save = cls.save
    def shifted(self, path):
        if self.last_tick == 1:
            return
        if self.last_tick == 2:
            self.last_tick = 10
            save(self, path)
            self.last_tick = 2
        return save(self, path)
    monkeypatch.setattr(cls, 'save', shifted)
    original = os.fsync
    with pytest.raises(ValueError, match='sync'):
        benchmark_module.benchmark(3)
    assert os.fsync is original


def test_wrong_barrier_order_with_equal_counts_is_rejected(monkeypatch):
    original_stat = benchmark_module.stat
    monkeypatch.setattr(benchmark_module, 'stat', SimpleNamespace(
        S_ISDIR=lambda mode: not original_stat.S_ISDIR(mode)))
    original = os.fsync
    with pytest.raises(ValueError, match='sync'):
        benchmark_module.benchmark(3)
    assert os.fsync is original


def test_stale_final_bytes_are_rejected(monkeypatch):
    cls = memory_type(monkeypatch)
    save = cls.save
    def stale(self, path):
        result = save(self, path)
        if self.last_tick == 2:
            path.write_bytes(b'stale')
        return result
    monkeypatch.setattr(cls, 'save', stale)
    original = os.fsync
    with pytest.raises(ValueError, match='content'):
        benchmark_module.benchmark(3)
    assert os.fsync is original


@pytest.mark.parametrize('times', [(10, 10), (11, 10), (0, float('nan'))])
def test_invalid_elapsed_is_rejected(monkeypatch, times):
    samples = iter(times)
    monkeypatch.setattr(benchmark_module, 'time', SimpleNamespace(perf_counter_ns=lambda: next(samples)))
    original = os.fsync
    with pytest.raises(ValueError, match='elapsed'):
        benchmark_module.benchmark(1)
    assert os.fsync is original


def test_sync_failure_restores_original(monkeypatch):
    def fail(_):
        raise OSError('injected sync failure')
    monkeypatch.setattr(os, 'fsync', fail)
    with pytest.raises(OSError, match='injected sync failure'):
        benchmark_module.benchmark(1)
    assert os.fsync is fail
