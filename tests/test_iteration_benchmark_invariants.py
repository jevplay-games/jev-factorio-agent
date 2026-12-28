"""Evidence gates for the synthetic iteration benchmark."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from benchmarks import benchmark_iteration_timing as bench
import jev_factorio.iteration_timing as timing


def test_failed_research_verification_restores_overrides(monkeypatch):
    enabled, fsync = timing.enabled, os.fsync
    monkeypatch.setattr(bench, 'verify_run', lambda path: {'complete': False})
    with pytest.raises((ValueError, RuntimeError), match='research'):
        bench.benchmark(10)
    assert timing.enabled is enabled and os.fsync is fsync


def test_failed_step_restores_overrides(monkeypatch):
    sys.path.insert(0, str(bench.ROOT / 'tests'))
    from test_solid_route_integration import Loop
    enabled, fsync = timing.enabled, os.fsync
    monkeypatch.setattr(Loop, 'step', lambda self: {'verified': False})
    with pytest.raises((ValueError, RuntimeError), match='step'):
        bench.benchmark(10)
    assert timing.enabled is enabled and os.fsync is fsync


@pytest.mark.parametrize('field', ['commands', 'commitments'])
def test_transient_paid_difference_is_detected(monkeypatch, field):
    sys.path.insert(0, str(bench.ROOT / 'tests'))
    from test_solid_route_integration import Loop
    original = Loop.step
    states = {}
    injections = []
    def step(loop):
        key = id(loop)
        _, n, saved = states.get(key, (loop, 0, None))
        if saved is not None:
            if field == 'commands': loop.backend.calls.pop()
            else: loop.memory.solid_commitments.clear(); loop.memory.solid_commitments.update(saved)
        result = original(loop)
        n += 1
        saved = None
        if n == 1 and loop.log_file.parent.name.endswith('-on'):
            if field == 'commands': loop.backend.calls.append(('transient', {})); saved = True
            else:
                from copy import deepcopy
                saved = deepcopy(loop.memory.solid_commitments)
                loop.memory.solid_commitments['transient'] = {'paid': True}
            injections.append(loop)
        states[key] = (loop, n, saved)
        return result
    monkeypatch.setattr(Loop, 'step', step)
    with pytest.raises((ValueError, RuntimeError), match='[Pp]aid'):
        bench.benchmark(10)
    assert len(injections) == 1
    assert injections[0].log_file.parent.name.endswith('-on')
    assert states[id(injections[0])][1:] == (3, None)


def test_missing_prior_timing_is_rejected(monkeypatch):
    sys.path.insert(0, str(bench.ROOT / 'tests'))
    from test_solid_route_integration import Loop
    original = Loop.step
    def step(loop):
        result = original(loop)
        if loop.log_file.parent.name.endswith('-on'):
            rows = loop.log_file.read_text().splitlines()
            if len(rows) == 3:
                records = [json.loads(row) for row in rows]
                records[1].pop('previous_iteration_timing')
                loop.log_file.write_text(''.join(json.dumps(row) + '\n' for row in records))
        return result
    monkeypatch.setattr(Loop, 'step', step)
    with pytest.raises((ValueError, RuntimeError), match='timing'):
        bench.benchmark(10)


def test_valid_paired_sample():
    result = bench.benchmark(10)
    assert result['paid_actions_state_and_sync_counts_equal'] is True
    assert result['native_speedup_inferred'] is False
    assert len(result['arms']['on']['sync_counts_per_sample']) == 10


def test_optimized_interpreter_rejects_failed_verification():
    code = """
from benchmarks import benchmark_iteration_timing as b
b.verify_run = lambda path: {'complete': False}
try:
    b.benchmark(10)
except (ValueError, RuntimeError) as exc:
    if 'research' not in str(exc): raise
else:
    raise SystemExit('failed verification accepted')
"""
    proc = subprocess.run([sys.executable, '-O', '-c', code], cwd=bench.ROOT,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr + proc.stdout
