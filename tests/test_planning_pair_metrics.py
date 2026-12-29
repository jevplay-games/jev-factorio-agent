"""Offline coverage for the composed planning benchmark's direct call metric."""
import json

import pytest

from benchmarks import benchmark_composed_planning as benchmark
from jev_factorio.controller import HierarchicalLoop


SCENARIOS = ('ready_science', 'ready_science_craft')


def test_current_compilation_counts(monkeypatch):
    original_compile = HierarchicalLoop._compile_candidates
    original_controller = benchmark.controller
    calls = []
    count = 0

    def compile_candidates(self, *args, **kwargs):
        nonlocal count
        count += 1
        return original_compile(self, *args, **kwargs)

    def capture_controller(*args, **kwargs):
        loop = original_controller(*args, **kwargs)
        work = loop._work_candidates
        sample_counts = []
        calls.append(sample_counts)

        def capture(snapshot):
            before = count
            result = work(snapshot)
            sample_counts.append(count - before)
            return result

        loop._work_candidates = capture
        return loop

    monkeypatch.setattr(HierarchicalLoop, '_compile_candidates', compile_candidates)
    monkeypatch.setattr(benchmark, 'controller', capture_controller)
    result = benchmark.benchmark(5)
    assert result['evidence'] == 'deterministic_fixture'
    assert result['native_claim'] is False
    assert calls == [[1] * 6, [1] * 6]  # One warmup and five samples each.
    for name in SCENARIOS:
        scenario = result['results'][name]
        assert scenario['stable_frontier']
        assert scenario['candidate_compilations'] == {
            'count': 5, 'median': 1, 'p95_nearest_rank': 1,
        }


def test_paired_compilation_counts_and_frontiers(monkeypatch):
    original_controller = benchmark.controller
    original_compile = HierarchicalLoop._compile_candidates
    frontiers = []
    count = 0

    def compile_candidates(self, *args, **kwargs):
        nonlocal count
        count += 1
        return original_compile(self, *args, **kwargs)

    def capture_controller(*args, **kwargs):
        loop = original_controller(*args, **kwargs)
        work = loop._work_candidates
        calls = []
        frontiers.append(calls)

        def capture(snapshot):
            before = count
            plans, blocker = work(snapshot)
            calls.append((count - before, json.dumps(
                {'plans': [plan.to_dict() for plan in plans], 'blocker': blocker},
                sort_keys=True)))
            return plans, blocker

        loop._work_candidates = capture
        return loop

    monkeypatch.setattr(HierarchicalLoop, '_compile_candidates', compile_candidates)
    monkeypatch.setattr(benchmark, 'controller', capture_controller)
    result = benchmark.paired_benchmark(5)
    assert result['evidence'] == 'paired_deterministic_fixture'
    assert result['native_claim'] is False
    for name, calls in zip(SCENARIOS, frontiers, strict=True):
        scenario = result['results'][name]
        assert scenario['paired_frontiers_equal']
        for arm, expected in [('current', 1), ('redundant_control', 2)]:
            assert scenario['arms'][arm]['candidate_compilations'] == {
                'count': 5, 'median': expected, 'p95_nearest_rank': expected,
            }
        assert len(calls) == 12  # Two warmups and five pairs.
        assert [call[0] for call in calls] == [1, 2, 1, 2, 2, 1, 1, 2, 2, 1, 1, 2]
        assert all(calls[i][1] == calls[i + 1][1] for i in range(2, 12, 2))


@pytest.mark.parametrize('change', ['plans', 'blocker'])
def test_paired_mismatch_restores_measurement_patches(monkeypatch, change):
    original_controller = benchmark.controller
    original_compile = HierarchicalLoop._compile_candidates
    original_init = benchmark.ReadyWorkPlanner.__init__
    original_visit = benchmark.FactoryPlanner._visit
    loops = []

    def changed_controller(*args, **kwargs):
        loop = original_controller(*args, **kwargs)
        loops.append(loop)
        work = loop._work_candidates
        calls = 0

        def changed(snapshot):
            nonlocal calls
            calls += 1
            plans, blocker = work(snapshot)
            if calls == 4:  # First measured control, after two warmups.
                if change == 'plans':
                    plans = list(reversed(plans)) + plans[:1]
                    assert plans
                else:
                    blocker += ' changed'
            return plans, blocker

        loop._work_candidates = changed
        return loop

    monkeypatch.setattr(benchmark, 'controller', changed_controller)
    with pytest.raises(RuntimeError, match='Paired arms changed frontier semantics'):
        benchmark.paired_benchmark(5)
    assert HierarchicalLoop._compile_candidates is original_compile
    assert benchmark.ReadyWorkPlanner.__init__ is original_init
    assert benchmark.FactoryPlanner._visit is original_visit
    assert len(loops) == 1
    assert '_compile_candidates' not in vars(loops[0])
