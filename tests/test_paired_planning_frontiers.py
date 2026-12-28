"""Paired fixture must measure the intended, stable science frontier."""
from copy import deepcopy
from dataclasses import replace
import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location(
    'benchmark_composed_planning',
    Path(__file__).resolve().parents[1] / 'benchmarks/benchmark_composed_planning.py',
)
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


def test_paired_benchmark_reports_both_science_fixtures():
    report = benchmark.paired_benchmark(5)
    assert report['samples_per_arm'] == 5
    assert set(report['results']) == {'ready_science', 'ready_science_craft'}
    assert all(result['paired_frontiers_equal'] for result in report['results'].values())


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
