"""Native facts must retain their declared types at the forecast boundary."""
from dataclasses import replace

import pytest

from jev_factorio.planning.coal_economic_binding import evaluate_bound_forecast
from jev_factorio.planning.coal_economic_proof import digest
from test_coal_economic_binding import facts
from test_coal_economic_proof import example


def with_source(native, **changes):
    return replace(native, sources=(replace(native.sources[0], **changes), *native.sources[1:]))


def with_load(native, **changes):
    power = native.power
    load = replace(power.existing_loads[0], **changes)
    return replace(native, power=replace(power, existing_loads=(load,)))


@pytest.mark.parametrize('change', [
    lambda n: replace(n, epoch=replace(n.epoch, actor_index=True)),
    lambda n: replace(n, epoch=replace(n.epoch, tick=float(n.epoch.tick))),
    lambda n: replace(n, epoch=replace(n.epoch, tick=memoryview(b'10000'))),
    lambda n: replace(n, actor_unit=float(n.actor_unit)),
    lambda n: replace(n, power=replace(n.power, generator_units=(12.0,))),
    lambda n: replace(n, power=replace(n.power, generator_units=(True,))),
    lambda n: replace(n, power=replace(n.power, generator_units=(memoryview(b'12'),))),
    lambda n: with_load(n, units=(13.0,)),
    lambda n: with_load(n, units=((unit for unit in (13,)),)),
    lambda n: with_load(n, drain_joules_per_tick=False),
    lambda n: with_source(n, target_unit=21.0),
    lambda n: with_source(n, remaining_ore=5000.0),
    lambda n: with_source(n, ore_mining_ticks=60.0),
    lambda n: with_source(n, consumer_max_joules_per_tick=1500.0),
    lambda n: with_source(n, consumer_stored_fuel_joules_lower=False),
    lambda n: with_source(n, consumer_stored_fuel_joules_upper=0.0),
    lambda n: replace(n, epoch={}),
    lambda n: replace(n, power=None),
    lambda n: replace(n, power=replace(n.power, existing_loads=(None,))),
    lambda n: replace(n, power=replace(n.power, generator_units=None)),
    lambda n: replace(n, sources=(None, *n.sources[1:])),
    lambda n: replace(n, sources=None),
    lambda n: replace(n, sources=tuple(reversed(n.sources))),
])
def test_malformed_native_terms_are_rejected(change):
    raw = example()
    native = facts(raw)
    with pytest.raises(ValueError):
        evaluate_bound_forecast(change(native), raw)


def test_original_native_fixture_keeps_canonical_result():
    raw = example()
    native = facts(raw)
    result = evaluate_bound_forecast(native, raw)
    assert result['forecast']['eligible'] is True
    assert result['forecast']['input_sha256'] == digest(raw)
    assert result['native_actor_unit'] == 321
    assert result['native_raw_sha256'] == native.raw_sha256
    assert result['mutation_authorized'] is False
    assert result['native_payback_proven'] is False
