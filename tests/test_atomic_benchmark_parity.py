"""Per-sample parity for the offline observation benchmark."""
import pytest

from benchmarks.benchmark_atomic_observation import benchmark
from jev_factorio.state import GameSnapshot


def inject_sample(monkeypatch, change, prepare=lambda value: None):
    original = GameSnapshot.for_jev
    calls = 0

    def altered(snapshot):
        nonlocal calls
        value = original(snapshot)
        prepare(value)
        calls += 1
        # The second arm starts at sample 1; alter only its fifth sample.
        if calls == 25:
            change(value)
        return value

    monkeypatch.setattr(GameSnapshot, 'for_jev', altered)


def test_transient_inventory_difference_fails_at_affected_sample(monkeypatch):
    inject_sample(monkeypatch, lambda value: value['inventory'].__setitem__('coal', 9))
    with pytest.raises(AssertionError, match=r'sample 5') as error:
        benchmark(20)
    assert 'coal' not in str(error.value)


def test_boolean_cannot_replace_integer_count(monkeypatch):
    inject_sample(monkeypatch,
                  lambda value: value['inventory'].__setitem__('coal', True),
                  lambda value: value['inventory'].__setitem__('coal', 1))
    with pytest.raises(AssertionError, match=r'sample 5'):
        benchmark(20)


def test_transient_diagnostics_do_not_affect_parity(monkeypatch):
    def change(value):
        for key in ('observation_snapshot_schema', 'observation_query_bounds',
                    'observation_anchor_diagnostics'):
            value['factory'][key] = {'different': True}
    inject_sample(monkeypatch, change)
    report = benchmark(20)
    assert report['matching_game_facts'] is True
    assert report['arms']['legacy_v1']['logical_operations_per_observation'] == {'rpc': 3, 'helpers': 4}
    assert report['arms']['atomic_v2']['logical_operations_per_observation'] == {'rpc': 1, 'helpers': 0}
