"""Offline current-source planning fixture. Run with PYTHONPATH=src:tests.

Compare the same fixtures/interpreter/host; these numbers are not native
latency, whole-iteration timing, or campaign throughput measurements.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import statistics
import sys
import tempfile
import time
import os
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SOURCE_FILES = (
    'src/jev_factorio/controller.py',
    'src/jev_factorio/buffer_controller.py',
    'src/jev_factorio/input_controller.py',
    'src/jev_factorio/capital_controller.py',
    'src/jev_factorio/planning/ready_work.py',
    'src/jev_factorio/planning/input_routes.py',
    'src/jev_factorio/planning/factory.py',
    'src/jev_factorio/planning/capital.py',
    'src/jev_factorio/planning/catalog.py',
    'tests/test_capital_investments.py',
    'tests/test_input_route_integration.py',
    'tests/test_maintenance_progress.py',
    'benchmarks/benchmark_composed_planning.py',
)


def benchmark_input_tree_sha256():
    """Fingerprint package and test Python, including transitive fixture imports."""
    paths = [
        *(ROOT / 'src/jev_factorio').rglob('*.py'),
        *(ROOT / 'tests').rglob('*.py'),
        ROOT / 'benchmarks/benchmark_composed_planning.py',
        ROOT / 'pyproject.toml',
    ]
    digest = hashlib.sha256()
    for path in sorted(paths):
        payload = path.read_bytes()
        relative = path.relative_to(ROOT).as_posix().encode()
        digest.update(len(relative).to_bytes(4, 'big'))
        digest.update(relative)
        digest.update(len(payload).to_bytes(8, 'big'))
        digest.update(payload)
    return digest.hexdigest()


LOADED_SELECTED_SOURCE_SHA256 = {
    path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
    for path in SOURCE_FILES
}
LOADED_INPUT_TREE_SHA256 = benchmark_input_tree_sha256()

# Capture provenance before loading the measured planner and fixture modules.
from jev_factorio.planning import capital
from jev_factorio.planning.catalog import Catalog
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.controller import HierarchicalLoop
from test_capital_investments import Backend as CapitalBackend, ITEM as CAPITAL_ITEM
from test_capital_investments import make_loop as make_capital_loop, scenario as capital_scenario
from test_input_route_integration import RouteLoop, controller
from test_maintenance_progress import progress_scenario


def assert_inputs_unchanged():
    if (LOADED_SELECTED_SOURCE_SHA256 != {
        path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
        for path in SOURCE_FILES
    } or LOADED_INPUT_TREE_SHA256 != benchmark_input_tree_sha256()):
        raise RuntimeError('Benchmark inputs changed after provenance capture')


def distribution(values):
    values=sorted(values)
    return {'count':len(values),'median':statistics.median(values),
            'p95_nearest_rank':values[math.ceil(.95*len(values))-1]}


def benchmark(samples):
    if not 5 <= samples <= 10000:
        raise ValueError('Choose 5..10000 samples')
    assert_inputs_unchanged()
    results={}
    for name,science in [('ready_science',20),('ready_science_craft',0)]:
        wall,cpu,builders,visits,compilations,signatures=[],[],[],[],[],set()
        original_init,original_visit=ReadyWorkPlanner.__init__,FactoryPlanner._visit
        original_compile = HierarchicalLoop._compile_candidates
        counts=Counter()
        def initialize(self,*args,**kwargs):
            counts['builders']+=1
            return original_init(self,*args,**kwargs)
        def expand(self,*args,**kwargs):
            counts['visits']+=1
            return original_visit(self,*args,**kwargs)
        def compile_candidates(self,*args,**kwargs):
            counts['compilations']+=1
            return original_compile(self,*args,**kwargs)
        with tempfile.TemporaryDirectory() as directory:
            backend,_=progress_scenario(science=science)
            loop=controller(backend,Path(directory),kind=RouteLoop)
            # One excluded warm-up. Clock/serialization noise is not a test gate.
            loop._work_candidates(backend.state)
            with patch.object(ReadyWorkPlanner,'__init__',initialize),patch.object(FactoryPlanner,'_visit',expand), \
                    patch.object(HierarchicalLoop,'_compile_candidates',compile_candidates):
                for _ in range(samples):
                    counts.clear()
                    w,c=time.perf_counter_ns(),time.process_time_ns()
                    plans,blocker=loop._work_candidates(backend.state)
                    cpu.append(time.process_time_ns()-c)
                    wall.append(time.perf_counter_ns()-w)
                    builders.append(counts['builders']);visits.append(counts['visits'])
                    compilations.append(counts['compilations'])
                    signatures.add(json.dumps({'plans':[p.to_dict() for p in plans],'blocker':blocker},sort_keys=True))
        results[name]={'wall_ns':distribution(wall),'process_cpu_ns':distribution(cpu),
                       'planner_constructors':distribution(builders),'expansion_visits':distribution(visits),
                       'candidate_compilations':distribution(compilations),
                       'stable_frontier':len(signatures)==1,
                       'frontier':json.loads(next(iter(signatures))) if len(signatures)==1 else None}
    assert_inputs_unchanged()
    return {'schema':1,'evidence':'deterministic_fixture','native_claim':False,
            'samples':samples,'clock':'perf_counter_ns','cpu_clock':'process_time_ns',
            'environment':{'python':sys.version.split()[0],'platform':platform.platform()},
            'selected_source_sha256':LOADED_SELECTED_SOURCE_SHA256,
            'benchmark_input_tree_sha256':LOADED_INPUT_TREE_SHA256,
            'measurement_limits':['Current-source scenarios, not paired pre/post source revisions.',
                                  'Input tree hashes package/test Python, benchmark script and pyproject; external dependencies are not hashed.',
                                  'No Factorio engine, provider, network or contention-controlled host.'],
            'results':results}


def _capital_research_wait_fixture(directory):
    data, snapshot = capital_scenario()
    # The paid science assembler can work through the next refill, so the
    # ordinary planner waits while the remaining research bill supports a gear offer.
    snapshot.factory['entities']['recipe:automation-science-pack']['input'][CAPITAL_ITEM] = 100
    backend = CapitalBackend(data, snapshot)
    loop = make_capital_loop(backend, directory / 'state.json', kind=RouteLoop)
    ordinary, blocker = loop._compile_candidates(snapshot)
    if (blocker or len(ordinary) != 1 or len(ordinary[0].steps) != 1
            or ordinary[0].steps[0].action != 'factory_wait'
            or ordinary[0].steps[0].effect != 'research_progress'):
        raise RuntimeError('capital_research_wait: expected an ordinary research wait')
    wait_id = ordinary[0].id
    # The controller still generates this wait but rejects it before selection.
    loop.memory.failures[wait_id] = 2
    return backend, loop, wait_id


def _failure_budget_rejections(loop, plans):
    """Observe the controller's post-capability failure-budget boundary only."""
    rejected = []
    for plan in plans:
        failures = loop._plan_failure_count(plan)
        if failures >= 2:
            rejected.append({'plan_id': plan.id, 'reason': 'plan_failure_budget',
                             'failures': failures})
    return rejected


def _assert_capital_frontier(plans, wait_id, rejections):
    marker = (plans[0].materials or {}).get(capital.MARKER, {}) if plans else {}
    if (len(plans) != 2 or not all(p.steps for p in plans)
            or marker.get('stage') != 'kit' or marker.get('spec', {}).get('item') != CAPITAL_ITEM
            or plans[0].steps[0].action != 'factory_craft'
            or plans[0].steps[0].parameters.get('recipe') != CAPITAL_ITEM
            or plans[1].id != wait_id or plans[1].steps[0].action != 'factory_wait'
            or plans[1].steps[0].effect != 'research_progress'):
        raise RuntimeError('capital_research_wait: expected a capital kit offer and research wait')
    if rejections != [{'plan_id': wait_id, 'reason': 'plan_failure_budget', 'failures': 2}]:
        raise RuntimeError('capital_research_wait: expected the research wait to exhaust its budget')


def _snapshot_inputs(snapshot):
    # The compiler overwrites this decision-local scratch field from memory.
    return {key: value for key, value in vars(snapshot).items()
            if key != '_planner_failure_budgets'}


def paired_benchmark(samples):
    """Compare current composition with one discarded, equivalent compilation.

    The control recreates the redundant *work* removed from the old adapter
    chain, while both arms use the same current, demand-aware scheduler. It is
    deliberately not a claim about an unmodified historical checkout.
    """
    if not 5 <= samples <= 10000:
        raise ValueError('Choose 5..10000 samples')
    assert_inputs_unchanged()
    results = {}
    for name, science in [('ready_science', 20), ('ready_science_craft', 0),
                          ('capital_research_wait', None)]:
        measures = {arm: {'wall_ns': [], 'process_cpu_ns': [],
                          'planner_constructors': [], 'expansion_visits': [],
                          'material_expansions': [], 'candidate_compilations': []}
                    for arm in ('current', 'redundant_control')}
        original_init, original_visit = ReadyWorkPlanner.__init__, FactoryPlanner._visit
        original_compile = HierarchicalLoop._compile_candidates
        original_material_demands = Catalog.material_demands
        counts = Counter()
        expected_action = (
            ('factory_insert', {'item': 'logistic-science-pack', 'role': 'utility:lab'})
            if science else ('factory_craft', {'recipe': 'logistic-science-pack'})
        )
        reference = None

        def initialize(self, *args, **kwargs):
            counts['builders'] += 1
            return original_init(self, *args, **kwargs)

        def expand(self, *args, **kwargs):
            counts['visits'] += 1
            return original_visit(self, *args, **kwargs)

        def expand_materials(self, *args, **kwargs):
            counts['material_expansions'] += 1
            return original_material_demands(self, *args, **kwargs)

        def compile_candidates(self, *args, **kwargs):
            counts['compilations'] += 1
            return original_compile(self, *args, **kwargs)

        with tempfile.TemporaryDirectory() as directory:
            wait_id = None
            if science is None:
                backend, loop, wait_id = _capital_research_wait_fixture(Path(directory))
            else:
                backend, _ = progress_scenario(science=science)
                loop = controller(backend, Path(directory), kind=RouteLoop)
            compile_once = loop._compile_candidates
            baseline_snapshot = deepcopy(_snapshot_inputs(backend.state))
            baseline_memory = deepcopy(vars(loop.memory))

            def check_fixture(phase, arm):
                if _snapshot_inputs(backend.state) != baseline_snapshot:
                    raise RuntimeError(f'{name}/{arm} ({phase}): planning snapshot changed')
                if vars(loop.memory) != baseline_memory:
                    raise RuntimeError(f'{name}/{arm} ({phase}): controller memory changed')

            def compile_with_discard(snapshot):
                compile_once(snapshot)  # The historical adapter's discarded work.
                return compile_once(snapshot)

            compilers = {'current': compile_once, 'redundant_control': compile_with_discard}
            for arm, compiler in compilers.items():
                check_fixture('before warm-up', arm)
                with patch.object(loop, '_compile_candidates', compiler):
                    loop._work_candidates(backend.state)
                check_fixture('after warm-up', arm)
            # Alternate measurements to reduce monotonic host drift.
            with patch.object(ReadyWorkPlanner, '__init__', initialize), \
                    patch.object(FactoryPlanner, '_visit', expand), \
                    patch.object(Catalog, 'material_demands', expand_materials), \
                    patch.object(HierarchicalLoop, '_compile_candidates', compile_candidates):
                for index in range(samples):
                    pair = {}
                    order = ('current', 'redundant_control') if index % 2 == 0 else (
                        'redundant_control', 'current')
                    for arm in order:
                        check_fixture('before measurement', arm)
                        counts.clear()
                        with patch.object(loop, '_compile_candidates', compilers[arm]):
                            wall_start, cpu_start = time.perf_counter_ns(), time.process_time_ns()
                            plans, blocker = loop._work_candidates(backend.state)
                            cpu_elapsed = time.process_time_ns() - cpu_start
                            wall_elapsed = time.perf_counter_ns() - wall_start
                        values = measures[arm]
                        values['wall_ns'].append(wall_elapsed)
                        values['process_cpu_ns'].append(cpu_elapsed)
                        values['planner_constructors'].append(counts['builders'])
                        values['expansion_visits'].append(counts['visits'])
                        values['material_expansions'].append(counts['material_expansions'])
                        values['candidate_compilations'].append(counts['compilations'])
                        frontier = json.dumps({'plans': [p.to_dict() for p in plans],
                                               'blocker': blocker}, sort_keys=True, allow_nan=False)
                        rejections = _failure_budget_rejections(loop, plans)
                        check_fixture('after measurement', arm)
                        pair[arm] = (frontier, rejections)
                    if pair['current'][0] != pair['redundant_control'][0]:
                        raise RuntimeError('Paired arms changed frontier semantics')
                    if pair['current'][1] != pair['redundant_control'][1]:
                        raise RuntimeError('Paired arms changed failure-budget rejections')
                    # Validate after timing both arms; compare every ordered plan
                    # body and the blocker, not just the expected first action.
                    if wait_id is not None:
                        _assert_capital_frontier(plans, wait_id, rejections)
                    else:
                        if not plans or not plans[0].steps:
                            raise RuntimeError(f'{name}: missing first science action')
                        step = plans[0].steps[0]
                        action, parameters = expected_action
                        if step.action != action or any(
                                step.parameters.get(key) != value
                                for key, value in parameters.items()):
                            raise RuntimeError(f'{name}: unexpected first science action')
                    if reference is None:
                        reference = pair['current']
                    elif reference != pair['current']:
                        raise RuntimeError(f'{name}: frontier changed between pairs')
        results[name] = {
            'arms': {arm: {key: distribution(values) for key, values in metrics.items()}
                     for arm, metrics in measures.items()},
            'paired_frontiers_equal': True,
            'paired_failure_budget_rejections_equal': True,
            'frontier': json.loads(reference[0]),
            'failure_budget_rejections': reference[1],
            'paired_cpu_delta_ns': distribution([
                redundant - current for redundant, current in zip(
                    measures['redundant_control']['process_cpu_ns'],
                    measures['current']['process_cpu_ns'])]),
            'paired_wall_delta_ns': distribution([
                redundant - current for redundant, current in zip(
                    measures['redundant_control']['wall_ns'],
                    measures['current']['wall_ns'])]),
        }
    assert_inputs_unchanged()
    return {'schema': 1, 'evidence': 'paired_deterministic_fixture', 'native_claim': False,
            'samples_per_arm': samples, 'clock': 'perf_counter_ns',
            'cpu_clock': 'process_time_ns',
            'environment': {'python': sys.version.split()[0], 'platform': platform.platform(),
                            'logical_cpus': os.cpu_count()},
            'selected_source_sha256': LOADED_SELECTED_SOURCE_SHA256,
            'benchmark_input_tree_sha256': LOADED_INPUT_TREE_SHA256,
            'control': 'one discarded full current-scheduler composition before the same final composition',
            'measurement_limits': [
                'Reconstructed redundant-work control, not an unmodified historical revision.',
                'Both arms use the corrected current scheduler and the same immutable fixture.',
                'No native game, provider, network, or controlled host contention.',
                'Timing differences are descriptive; no tiny-time threshold is an acceptance gate.',
            ], 'results': results}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--samples',type=int,default=100)
    p.add_argument('--paired',action='store_true',help='compare equivalent current-scheduler control')
    args=p.parse_args()
    print(json.dumps(paired_benchmark(args.samples) if args.paired else benchmark(args.samples),
                     indent=2,sort_keys=True,allow_nan=False))
