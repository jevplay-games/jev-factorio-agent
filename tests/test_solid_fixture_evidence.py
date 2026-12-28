"""The offline benchmark must reject consistent but incorrect double evidence."""
import pytest

from benchmarks import solid_routes_fixture as fixture


@pytest.mark.parametrize('repetitions', [1, 2])
def test_fixture_reports_each_synthetic_arm(repetitions):
    report = fixture.run(repetitions)
    assert report['evidence_kind'] == 'python_lua52_api_doubles_not_native_game'
    assert not report['native_transport_verified']
    for arm, method in [('coal_to_fuel', 'exclusive_fuel_lower_bound'),
                        ('gear_to_assembler_input', 'stoichiometric_balance')]:
        result = report['arms'][arm]
        evidence = result['evidence']
        assert result['wall']['samples'] == result['process_cpu']['samples'] == repetitions
        assert evidence['paid_components'] == (5 if arm == 'coal_to_fuel' else 4)
        assert evidence['method'] == method
        assert evidence['observed_sent'] == evidence['observed_received'] == 3
        assert evidence['positive_samples'] == 3
        assert evidence['unattributed_loss'] == 0
        assert evidence['backpressure_retains_history_but_not_current_flow'] is True


@pytest.mark.parametrize('repetitions', [1, 2])
@pytest.mark.parametrize('adjustment', [-1, 1])
@pytest.mark.parametrize('fuel', [False, True])
def test_incorrect_payment_is_rejected(monkeypatch, repetitions, adjustment, fuel):
    original = fixture.wire

    def wire(*args, **kwargs):
        factory, state, lua, calls = original(*args, **kwargs)
        build = factory.execute
        kwargs_fuel = kwargs.get('fuel', False)

        def execute(*args, **kwargs):
            result = build(*args, **kwargs)
            if kwargs_fuel == fuel:
                lua.globals().paid_calls += adjustment
            return result

        factory.execute = execute
        return factory, state, lua, calls

    monkeypatch.setattr(fixture, 'wire', wire)
    with pytest.raises(AssertionError):
        fixture.run(repetitions)


@pytest.mark.parametrize('repetitions', [1, 2])
@pytest.mark.parametrize('fault', ['history', 'reason', 'sent', 'samples', 'loss', 'method'])
@pytest.mark.parametrize('fuel', [False, True])
def test_consistent_wrong_telemetry_is_rejected(monkeypatch, repetitions, fault, fuel):
    original = fixture.wire

    def wire(*args, **kwargs):
        factory, state, lua, calls = original(*args, **kwargs)
        observe = factory.observe

        def corrupt(snapshot):
            result = observe(snapshot)
            if kwargs.get('fuel', False) != fuel:
                return result
            for row in snapshot.factory['solid_routes']['routes'].values():
                flow = row['flow']
                if not flow:
                    continue
                if row['reason'] == 'backpressure':
                    if fault == 'history':
                        flow['received'] = 2
                    elif fault == 'reason':
                        row['reason'] = 'no_power'
                elif flow['received'] == 3:
                    if fault == 'sent':
                        flow['sent'] = 4
                    elif fault == 'samples':
                        flow['positive_samples'] = 4
                    elif fault == 'loss':
                        flow['sent'], flow['unattributed_loss'] = 4, 1
                    elif fault == 'method':
                        flow['method'] = 'incorrect_method'
            return result

        factory.observe = corrupt
        return factory, state, lua, calls

    monkeypatch.setattr(fixture, 'wire', wire)
    with pytest.raises((AssertionError, ValueError)):
        fixture.run(repetitions)


@pytest.mark.parametrize('clock', ['perf_counter_ns', 'process_time_ns'])
@pytest.mark.parametrize('end', [10, 9])
def test_nonpositive_clock_delta_is_rejected(monkeypatch, clock, end):
    readings = iter([10, end])
    monkeypatch.setattr(fixture.time, clock, lambda: next(readings))
    with pytest.raises(AssertionError):
        fixture.run(1)
