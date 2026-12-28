"""The benchmark must validate every result, even with assertions disabled."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
BENCHMARK = ROOT / 'benchmarks' / 'benchmark_material_indexing.py'


def test_historical_results_describe_their_original_validation():
    doc = (ROOT / 'docs' / 'MATERIAL_INDEXING_PERFORMANCE.md').read_text()
    historical = doc.split('## Historical microbenchmark', 1)[1].split('| Recipes', 1)[0]
    assert 'compared only one initial result from each arm using Python equality' in historical
    assert 'timed and profile results were not checked' in historical
    assert 'These checks were not part\nof the historical run shown below.' in historical


def run_benchmark(output, optimized, arm=None, invocation=None):
    script = '''
import runpy
import sys
sys.path.insert(0, sys.argv[1])
from catalog_fixture import load_reference
from jev_factorio.planning.catalog import Catalog
arm, invocation = sys.argv[3], int(sys.argv[4])
if arm != 'none':
    cls = load_reference()[0].Catalog if arm == 'before' else Catalog
    original = cls.material_demands
    count = [0]
    def injected(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        count[0] += 1
        if count[0] == invocation:
            key = next(iter(result.batches))
            result.batches[key] = float(result.batches[key])
        return result
    cls.material_demands = injected
sys.argv = [sys.argv[2], '--sizes', '8', '16', '--samples', '3', '--output', sys.argv[5]]
runpy.run_path(sys.argv[0], run_name='__main__')
'''
    command = [sys.executable] + (['-O'] if optimized else []) + [
        '-c', script, str(BENCHMARK.parent), str(BENCHMARK), arm or 'none',
        str(invocation or 0), str(output)]
    return subprocess.run(command, cwd=ROOT, text=True, capture_output=True,
                          env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')})


@pytest.mark.parametrize('optimized', [False, True])
def test_small_fixture_publishes_valid_report(tmp_path, optimized):
    output = tmp_path / 'result.json'
    result = run_benchmark(output, optimized)
    assert result.returncode == 0, result.stderr
    cases = json.loads(output.read_text())['cases']
    assert [case['recipes'] for case in cases] == [8, 16]
    for case in cases:
        assert case['before']['n'] == case['after']['n'] == 3
        assert len(case['raw_ms']['before']) == len(case['raw_ms']['after']) == 3
        assert 'function calls' in case['profile_before']
        assert 'function calls' in case['profile_after']
    original = output.read_bytes()
    result = run_benchmark(output, optimized)
    assert result.returncode != 0
    assert output.read_bytes() == original


# Reference invocation 1 captures the expected value; candidate has no setup call.
@pytest.mark.parametrize(('arm', 'invocation'), [
    ('before', 2), ('after', 1),  # warmup
    ('before', 6), ('after', 5),  # last timed sample
    ('before', 7), ('after', 6),  # profile
])
@pytest.mark.parametrize('optimized', [False, True])
def test_mismatch_never_publishes_report(tmp_path, optimized, arm, invocation):
    output = tmp_path / 'result.json'
    result = run_benchmark(output, optimized, arm, invocation)
    assert result.returncode != 0, result.stdout
    assert 'mismatch' in result.stderr.lower()
    assert not output.exists()


@pytest.mark.parametrize(('actual', 'matches'), [
    ({'batches': {'a': 1}, 'remaining': {'ore': 1.0}}, True),
    ({'remaining': {'ore': 1.0}, 'batches': {'a': 1}}, True),
    ({'batches': {'a': True}, 'remaining': {'ore': 1.0}}, False),
    ({'batches': {'a': 1.0}, 'remaining': {'ore': 1.0}}, False),
    ({'batches': {'a': 1}, 'remaining': {'ore': 1}}, False),
    ({'batches': {'a': 1}}, False),
    ({'batches': {'a': 1}, 'remaining': {'ore': 1.0}, 'extra': {}}, False),
])
def test_complete_result_comparison(monkeypatch, actual, matches):
    monkeypatch.syspath_prepend(str(BENCHMARK.parent))
    from benchmark_material_indexing import equal_typed

    expected = {'batches': {'a': 1}, 'remaining': {'ore': 1.0}}
    assert equal_typed(expected, actual) is matches
