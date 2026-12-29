"""Paired fixtures must measure stable science and capital frontiers."""
from copy import deepcopy
from dataclasses import replace
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


spec = importlib.util.spec_from_file_location(
    'benchmark_composed_planning',
    Path(__file__).resolve().parents[1] / 'benchmarks/benchmark_composed_planning.py',
)
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


@pytest.mark.parametrize('coarse_clock', [False, True])
def test_paired_benchmark_reports_science_and_active_capital(tmp_path, monkeypatch, coarse_clock):
    if coarse_clock:
        monkeypatch.setattr(benchmark, 'time', SimpleNamespace(
            perf_counter_ns=lambda: 0, process_time_ns=lambda: 0))
    report = benchmark.paired_benchmark(5)
    assert report['samples_per_arm'] == 5
    assert set(report['results']) == {'ready_science', 'ready_science_craft', 'capital_research_wait'}
    assert all(result['paired_frontiers_equal'] and result['paired_failure_budget_rejections_equal']
               for result in report['results'].values())

    result = report['results']['capital_research_wait']
    offer, wait = result['frontier']['plans']
    assert offer['materials'][benchmark.capital.MARKER]['stage'] == 'kit'
    assert wait['steps'][0]['effect'] == 'research_progress'
    assert result['frontier']['blocker'] == ''
    assert result['failure_budget_rejections'] == [
        {'plan_id': wait['id'], 'reason': 'plan_failure_budget', 'failures': 2}]

    for arm, compilations in [('current', 1), ('redundant_control', 2)]:
        metrics = result['arms'][arm]
        assert metrics['candidate_compilations'] == {
            'count': 5, 'median': compilations, 'p95_nearest_rank': compilations}
        for key in ('wall_ns', 'process_cpu_ns'):
            metric = metrics[key]
            assert metric['count'] == 5
            assert 0 <= metric['median'] <= metric['p95_nearest_rank']
            if coarse_clock:
                assert metric['p95_nearest_rank'] == 0
        for key in ('planner_constructors', 'expansion_visits', 'material_expansions'):
            metric = metrics[key]
            assert metric['count'] == 5
            assert 0 < metric['median'] <= metric['p95_nearest_rank']
    for key in ('expansion_visits', 'material_expansions'):
        assert result['arms']['redundant_control'][key]['median'] > result['arms']['current'][key]['median']
    for key in ('paired_wall_delta_ns', 'paired_cpu_delta_ns'):
        assert result[key]['count'] == 5

    # Check the benchmark's rejection evidence against the real controller's
    # preselection diagnostics, without dispatching any synthetic action.
    backend, loop, _ = benchmark._capital_research_wait_fixture(tmp_path)

    class SelectionReached(Exception):
        pass

    def stop_at_selection(plans):
        assert [plan.id for plan in plans] == [offer['id']]
        raise SelectionReached

    monkeypatch.setattr(loop, '_fallback_plan', stop_at_selection)
    with pytest.raises(SelectionReached):
        loop.step()
    diagnostics = loop._planning_diagnostics
    assert diagnostics['generated_plan_ids'] == [offer['id'], wait['id']]
    assert diagnostics['failure_budget_rejections'] == result['failure_budget_rejections']
    assert not backend.calls


@pytest.mark.parametrize(('call', 'arm', 'phase'), [
    (1, 'current', 'warm-up'),
    (2, 'redundant_control', 'warm-up'),
    (3, 'current', 'measurement'),
    (4, 'redundant_control', 'measurement'),
])
@pytest.mark.parametrize(('field', 'message'), [
    ('research', 'planning snapshot changed'),
    ('commitment', 'controller memory changed'),
])
def test_paired_benchmark_rejects_input_mutations_without_output_changes(
        monkeypatch, call, arm, phase, field, message):
    original_fixture = benchmark._capital_research_wait_fixture
    calls = 0

    def injected_fixture(directory):
        backend, loop, wait_id = original_fixture(directory)
        original = loop._work_candidates

        def candidates(snapshot):
            nonlocal calls
            calls += 1
            plans, blocker = original(snapshot)
            if calls == call:
                # Mutate after planning so the return value cannot reveal the drift.
                if field == 'research':
                    snapshot.researched.append('unrelated-technology')
                else:
                    loop.memory.capital_investment = {'stage': 'kit'}
            return plans, blocker

        monkeypatch.setattr(loop, '_work_candidates', candidates)
        return backend, loop, wait_id

    monkeypatch.setattr(benchmark, '_capital_research_wait_fixture', injected_fixture)
    with pytest.raises(RuntimeError, match=rf'capital_research_wait/{arm} \(after {phase}\): {message}'):
        benchmark.paired_benchmark(5)
    assert calls == call  # No subsequent arm sees the mutated input.


@pytest.mark.parametrize(('change', 'message'), [
    ('order', 'Paired arms changed frontier semantics'),
    ('body', 'Paired arms changed frontier semantics'),
    ('blocker', 'Paired arms changed frontier semantics'),
    ('rejection', 'Paired arms changed failure-budget rejections'),
    ('missing_offer', 'expected a capital kit offer and research wait'),
    ('missing_rejection', 'expected the research wait to exhaust its budget'),
])
def test_paired_benchmark_refuses_bad_capital_evidence(monkeypatch, change, message):
    original_fixture = benchmark._capital_research_wait_fixture
    original_material_demands = benchmark.Catalog.material_demands
    loops = []

    def injected_fixture(directory):
        backend, loop, wait_id = original_fixture(directory)
        loops.append(loop)
        original = loop._work_candidates
        calls = 0
        original_count = loop._plan_failure_count

        def candidates(snapshot):
            nonlocal calls
            calls += 1
            plans, blocker = original(snapshot)
            if change == 'missing_offer':
                plans = plans[1:]
            if calls == 4:  # First measured redundant control, after warm-ups.
                if change == 'order':
                    plans = list(reversed(plans))
                elif change == 'body':
                    plans = [replace(plans[0], description='Different body'), plans[1]]
                elif change == 'blocker':
                    blocker = 'Different blocker'
            return plans, blocker

        def failure_count(plan):
            if plan.id == wait_id and (change == 'missing_rejection'
                                         or change == 'rejection' and calls == 4):
                return 1
            return original_count(plan)

        monkeypatch.setattr(loop, '_work_candidates', candidates)
        monkeypatch.setattr(loop, '_plan_failure_count', failure_count)
        return backend, loop, wait_id

    monkeypatch.setattr(benchmark, '_capital_research_wait_fixture', injected_fixture)
    with pytest.raises(RuntimeError, match=message):
        benchmark.paired_benchmark(5)
    assert benchmark.Catalog.material_demands is original_material_demands
    assert len(loops) == 1 and '_compile_candidates' not in vars(loops[0])


@pytest.mark.parametrize('science', [20, 0])
@pytest.mark.parametrize('change', ['empty', 'wrong_action', 'wrong_parameter', 'later_plans', 'later_blocker'])
def test_paired_benchmark_rejects_matching_bad_frontiers_and_restores_instrumentation(
        monkeypatch, science, change):
    original_controller = benchmark.controller
    original_init = benchmark.ReadyWorkPlanner.__init__
    original_visit = benchmark.FactoryPlanner._visit
    loops = []

    def injected_controller(backend, *args, **kwargs):
        loop = original_controller(backend, *args, **kwargs)
        loops.append(loop)
        original = loop._work_candidates
        calls = 0

        def injected(snapshot):
            nonlocal calls
            calls += 1
            plans, blocker = original(snapshot)
            if backend.state.inventory['logistic-science-pack'] != science or calls <= 2:
                return plans, blocker
            if change == 'empty':
                return [], blocker
            if change == 'wrong_action':
                plans = deepcopy(plans)
                first = plans[0]
                step = replace(first.steps[0], action='mine_coal')
                plans[0] = replace(first, steps=(step, *first.steps[1:]))
            if change == 'wrong_parameter':
                plans = deepcopy(plans)
                key = 'role' if science else 'recipe'
                plans[0].steps[0].parameters[key] = 'unexpected'
            if change == 'later_plans' and calls >= 5:
                plans = deepcopy(plans)
                plans[0].steps[0].parameters['injected_change'] = True
            if change == 'later_blocker' and calls >= 5:
                blocker = 'injected change'
            return plans, blocker

        loop._work_candidates = injected
        return loop

    monkeypatch.setattr(benchmark, 'controller', injected_controller)
    message = ('missing first science action' if change == 'empty' else
               'unexpected first science action' if change in ('wrong_action', 'wrong_parameter') else
               'frontier changed between pairs')
    with pytest.raises(RuntimeError, match=message):
        benchmark.paired_benchmark(5)
    assert benchmark.ReadyWorkPlanner.__init__ is original_init
    assert benchmark.FactoryPlanner._visit is original_visit
    assert all('_compile_candidates' not in vars(loop) for loop in loops)
