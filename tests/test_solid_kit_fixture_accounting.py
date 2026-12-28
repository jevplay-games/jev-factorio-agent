"""The benchmark must reject contradictions in its own fixture evidence."""
from copy import deepcopy
import subprocess
import sys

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
    None, 'missing_call', 'wrong_part', 'wrong_receipt', 'wrong_route', 'duplicate_call',
    'no_prerequisite', 'late_prerequisite', 'unexpected_action', 'negative_inventory',
    'cable_only', 'returned_inserters', 'premature_craft', 'extra_extract',
    'wrong_source', 'zero_extract', 'unknown_recipe', 'negative_batches', 'invalid_start',
    'funding', 'commitment', 'failure', 'claimed_flow',
])
def test_fixture_evidence_replay(monkeypatch, contradiction, completed_fixture):
    result, memory, state, calls = completed_fixture
    original = benchmark.kit_loop

    def modified(path):
        loop, backend = original(path)
        backend.calls = deepcopy(calls)
        loop.memory = deepcopy(memory)
        if contradiction == 'invalid_start':
            backend.state.inventory['inserter'] = False

        class Wrapper:
            memory = loop.memory
            catalog = loop.catalog

            def step(self):
                backend.state = deepcopy(state)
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
                elif contradiction == 'cable_only':
                    calls[:] = [call for call in calls if call[0] == solid_routes.COMMAND
                                or call[1].get('recipe') == 'copper-cable']
                elif contradiction == 'returned_inserters':
                    backend.state.inventory['inserter'] += 2
                elif contradiction == 'premature_craft':
                    calls[0], calls[1] = calls[1], calls[0]
                elif contradiction in ('extra_extract', 'wrong_source', 'zero_extract'):
                    extract = next(p for a, p in calls if a == 'factory_extract')
                    if contradiction == 'extra_extract':
                        extract['quantity'] += 1
                        backend.state.inventory[extract['item']] += 1
                    elif contradiction == 'zero_extract':
                        calls.insert(0, ('factory_extract', dict(extract, quantity=0)))
                    else:
                        extract['role'] = 'missing'
                elif contradiction == 'unknown_recipe':
                    calls[0][1]['recipe'] = 'unknown'
                elif contradiction == 'negative_batches':
                    calls.insert(0, ('factory_craft', {'recipe': 'copper-cable', 'batches': -1}))
                    calls[1][1]['batches'] += 1
                elif contradiction == 'funding': loop.memory.solid_funding = {'unexpected': True}
                elif contradiction == 'commitment': loop.memory.solid_commitments[ROUTE]['layout'] = 'other'
                elif contradiction == 'failure': loop.memory.failures['unexpected'] = 1
        return Wrapper(), backend

    monkeypatch.setattr(benchmark, 'kit_loop', modified)
    if contradiction is None:
        assert benchmark.run_fixture() == result
        return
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
