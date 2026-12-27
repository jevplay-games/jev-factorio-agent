"""The benchmark must reject contradictions in its own fixture evidence."""
from copy import deepcopy
import subprocess
import sys
from types import SimpleNamespace

import pytest

from benchmarks import solid_kit_acquisition as benchmark
from jev_factorio import solid_routes
from solid_routes_fixtures import ROUTE


@pytest.fixture(scope='module')
def completed_fixture():
    captured = []
    original = benchmark.kit_loop

    def capture(path):
        loop, backend = original(path)
        captured.append((loop, backend))
        return loop, backend

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(benchmark, 'kit_loop', capture)
        result = benchmark.run_fixture()
    loop, backend = captured[0]
    return result, deepcopy(loop.memory), deepcopy(backend.state), deepcopy(backend.calls)


def test_normal_fixture(completed_fixture):
    result, _, _, _ = completed_fixture
    assert result['schema'] == 1 and result['evidence_kind'] == 'deterministic_fixture'
    assert result['paid_components'] == result['construction_actions'] == 4
    assert result['funding_released'] and result['paid_commitment_retained']
    assert not result['flow_proven'] and result['failures'] == {}


@pytest.mark.parametrize('contradiction', [
    'missing_call', 'wrong_part', 'wrong_receipt', 'wrong_route', 'duplicate_call',
    'no_prerequisite', 'late_prerequisite', 'unexpected_action', 'negative_inventory',
    'funding', 'commitment', 'failure', 'claimed_flow',
])
def test_contradictory_evidence_is_rejected(monkeypatch, contradiction, completed_fixture):
    _, memory, state, calls = completed_fixture

    def modified(path):
        backend = SimpleNamespace(state=deepcopy(state), calls=deepcopy(calls))
        loop = SimpleNamespace(memory=deepcopy(memory))
        class Wrapper:
            memory = loop.memory

            def step(self):
                return {'verified': True}

            def _observe(self):
                calls = backend.calls
                builds = [i for i, (a, _) in enumerate(calls) if a == solid_routes.COMMAND]
                if contradiction == 'missing_call': calls.pop(builds[-1])
                elif contradiction == 'wrong_part': calls[builds[-1]][1]['part'] = 'other'
                elif contradiction == 'wrong_receipt': calls[builds[-1]][1]['receipt'] = 'other'
                elif contradiction == 'wrong_route': calls[builds[-1]][1]['route'] = 'other'
                elif contradiction == 'duplicate_call': calls.append(deepcopy(calls[builds[-1]]))
                elif contradiction == 'no_prerequisite': calls[:] = [calls[i] for i in builds]
                elif contradiction == 'late_prerequisite': calls.append(calls.pop(0))
                elif contradiction == 'unexpected_action': calls.insert(0, ('idle', {}))
                elif contradiction == 'negative_inventory': backend.state.inventory['coal'] = -1
                elif contradiction == 'funding': loop.memory.solid_funding = {'unexpected': True}
                elif contradiction == 'commitment': loop.memory.solid_commitments[ROUTE]['layout'] = 'other'
                elif contradiction == 'failure': loop.memory.failures['unexpected'] = 1
        return Wrapper(), backend

    monkeypatch.setattr(benchmark, 'kit_loop', modified)
    if contradiction == 'claimed_flow':
        monkeypatch.setattr(solid_routes, 'flow_complete', lambda *args: True)
    with pytest.raises(RuntimeError):
        benchmark.run_fixture()


def test_gate_survives_python_optimization():
    script = '''
from benchmarks import solid_kit_acquisition as b
original = b.kit_loop
def altered(path):
    loop, backend = original(path)
    class Wrapper:
        def __getattr__(self, name): return getattr(loop, name)
        def _observe(self):
            result = loop._observe()
            backend.calls.pop()
            return result
    return Wrapper(), backend
b.kit_loop = altered
try:
    b.run_fixture()
except RuntimeError as error:
    raise SystemExit(0 if 'action sequence' in str(error) else 2)
raise SystemExit(1)
'''
    completed = subprocess.run([sys.executable, '-O', '-c', script], capture_output=True, text=True)
    assert completed.returncode == 0, completed.stderr
