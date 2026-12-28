"""The synthetic benchmark must reject incorrect policy and timing evidence."""
import subprocess
import sys

import pytest

from benchmarks import benchmark_outpost_fuel_scope as benchmark
from jev_factorio import mining_outposts


@pytest.mark.parametrize('name,count,quantity', [
    ('no_downstream_demand', 2, 8),
    ('buffer_covers_demand', 2, 8),
    ('carried_covers_demand', 2, 8),
    ('genuine_downstream_shortfall', 3, 12),
])
def test_expected_scenarios(name, count, quantity):
    report = benchmark.run(2)
    row = report['scenarios'][name]
    assert (row['action'], row['consumer_count'], row['coal_requested'],
            row['combined_deficit']) == ('factory_gather', count, quantity, quantity)
    assert row['wall']['samples'] == row['process_cpu']['samples'] == 2
    assert report['native_validation'] is False
    assert report['deployed_source_readback'] is False
    assert report['native_trips_measured'] is None
    assert report['native_science_per_wall_minute'] is None


def corrupt_fixture(monkeypatch, change):
    original = benchmark.mixed_fixture
    calls = 0

    def fixture(**options):
        nonlocal calls
        state, catalog, planner = original(**options)
        need = planner._need
        calls += 1
        current = calls

        def altered(*args):
            plan = need(*args)
            change(plan, current)
            return plan

        planner._need = altered
        return state, catalog, planner

    monkeypatch.setattr(benchmark, 'mixed_fixture', fixture)


def test_consistently_wrong_group_is_rejected(monkeypatch):
    def change(plan, _):
        evidence = plan.materials['fuel_service']
        evidence['consumers'].append({'role': 'out:arm'})
        evidence['consumer_count'] = 3
        evidence['combined_deficit'] = 12
        plan.steps[0].parameters['quantity'] = 12
    corrupt_fixture(monkeypatch, change)
    with pytest.raises(ValueError):
        benchmark.run(2)


def test_swapped_role_with_equal_totals_is_rejected(monkeypatch):
    def change(plan, _):
        evidence = plan.materials['fuel_service']
        role = mining_outposts.role('copper-ore', 'drill')
        next(r for r in evidence['consumers'] if r['role'] == role)['role'] = 'out:arm'
    corrupt_fixture(monkeypatch, change)
    with pytest.raises(ValueError):
        benchmark.run(2)


def test_bad_intermediate_sample_is_rejected(monkeypatch):
    def change(plan, call):
        if call == 3:
            plan.steps[0].parameters['quantity'] = 9
    corrupt_fixture(monkeypatch, change)
    with pytest.raises(ValueError):
        benchmark.run(3)


def test_disallowed_plan_is_rejected(monkeypatch):
    from jev_factorio.skills import Step
    original = Step.allowed
    calls = 0

    def allowed(self, state):
        nonlocal calls
        calls += 1
        return False if calls == 3 else original(self, state)

    monkeypatch.setattr(Step, 'allowed', allowed)
    with pytest.raises(ValueError):
        benchmark.run(3)


@pytest.mark.parametrize('count', [0, -1, 1001, 1.5, True, '2'])
def test_invalid_repetitions(count):
    with pytest.raises(ValueError):
        benchmark.run(count)


@pytest.mark.parametrize('clock', ['perf_counter_ns', 'process_time_ns'])
def test_reversed_clock_is_rejected(monkeypatch, clock):
    ticks = iter([10, 9])
    monkeypatch.setattr(benchmark, clock, lambda: next(ticks))
    with pytest.raises(ValueError):
        benchmark.run(1)


def test_validation_survives_optimized_python():
    code = '''\nfrom benchmarks import benchmark_outpost_fuel_scope as b\noriginal = b.mixed_fixture\ndef fixture(**options):\n    state, catalog, planner = original(**options)\n    need = planner._need\n    def wrong(*args):\n        plan = need(*args)\n        plan.steps[0].parameters['quantity'] = 99\n        return plan\n    planner._need = wrong\n    return state, catalog, planner\nb.mixed_fixture = fixture\nb.run(1)\n'''
    result = subprocess.run([sys.executable, '-O', '-c', code], capture_output=True, text=True)
    assert result.returncode != 0
    assert 'ValueError' in result.stderr
