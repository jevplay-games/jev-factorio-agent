"""Reconcile a declared forecast with independently decoded native facts.

This is a source-only calculation boundary. A caller must separately retain the
actual query/response provenance, manual delivery receipts, acquisition proof,
connector ownership and an atomic first-payment observation. Neither a Python
object nor a positive forecast is native action authority.
"""
from __future__ import annotations

from dataclasses import fields

from ..coal_economic_observation import NativeEconomics, SourceFacts
from .coal_economic_proof import EconomicInput, Epoch, Load, Power, _hash, _integer, _text, digest
from .coal_economics import evaluate


def _shallow_fields(record: Epoch | Power | Load) -> dict[str, object]:
    """Leave unchecked values untouched so the parsers can reject them."""
    return {field.name: getattr(record, field.name) for field in fields(record)}


def _validate_native_terms(native: NativeEconomics) -> None:
    """Validate observed terms without inventing any forecast-specific inputs."""
    if type(native.epoch) is not Epoch or type(native.power) is not Power:
        raise ValueError('Malformed native epoch or power')
    power = native.power
    if (type(power.generator_units) is not tuple or type(power.existing_loads) is not tuple
            or any(type(load) is not Load or type(load.units) is not tuple
                   for load in power.existing_loads)):
        raise ValueError('Malformed native power groups')
    Epoch.parse(_shallow_fields(native.epoch))
    power_data = _shallow_fields(power)
    power_data['generator_units'] = list(power.generator_units)
    power_data['existing_loads'] = [
        {**_shallow_fields(load), 'units': list(load.units)} for load in power.existing_loads
    ]
    Power.parse(power_data)
    if type(native.sources) is not tuple or not 2 <= len(native.sources) <= 4:
        raise ValueError('Malformed native coal sources')
    for row in native.sources:
        if type(row) is not SourceFacts:
            raise ValueError('Malformed native coal source')
        _text(row.target_role)
        _integer(row.target_unit, 1)
        _text(row.layout)
        _integer(row.remaining_ore, 0, 10**9)
        _integer(row.ore_mining_ticks, 1, 3600)
        _integer(row.consumer_max_joules_per_tick, 1, 10**9)
        lower = _integer(row.consumer_stored_fuel_joules_lower, 0, 10**12)
        upper = _integer(row.consumer_stored_fuel_joules_upper, lower, 10**12)
        if upper - lower > 1:
            raise ValueError('Burner stock rounding interval is unsupported')


def evaluate_bound_forecast(native: NativeEconomics, declared: dict) -> dict:
    """Evaluate only a forecast whose observed terms exactly match typed facts."""
    if type(native) is not NativeEconomics or native.mutation_authorized is not False \
            or native.native_payback_proven is not False:
        raise ValueError('Unqualified native coal economics facts')
    _integer(native.actor_unit, 1)
    _hash(native.raw_sha256)
    _hash(native.bundle_sha256)
    _validate_native_terms(native)
    evidence = EconomicInput.parse(declared)
    if (evidence.epoch != native.epoch or evidence.bundle_sha256 != native.bundle_sha256
            or evidence.power != native.power or len(evidence.sources) != len(native.sources)):
        raise ValueError('Coal forecast differs from native epoch, bundle or power')
    if tuple(row.target_role for row in native.sources) != tuple(sorted(row.target_role for row in native.sources)):
        raise ValueError('Native coal sources are unordered')
    for stated, observed in zip(evidence.sources, native.sources):
        exact = ('target_role', 'target_unit', 'layout', 'remaining_ore', 'ore_mining_ticks',
                 'consumer_max_joules_per_tick', 'consumer_stored_fuel_joules_lower',
                 'consumer_stored_fuel_joules_upper')
        if any(getattr(stated, field) != getattr(observed, field) for field in exact):
            raise ValueError('Coal forecast source differs from native facts')
        if stated.mining_speed_ppm != 500_000:
            raise ValueError('Coal mining rate differs from qualified native prototype')
    result = evaluate(evidence.to_dict())
    # Verify the canonical calculator cannot silently omit the native terms.
    if result['input_sha256'] != digest(evidence.to_dict()) or result['mutation_authorized'] is not False:
        raise ValueError('Coal forecast calculation is not canonical')
    return {'forecast': result, 'native_raw_sha256': native.raw_sha256,
            'native_actor_unit': native.actor_unit, 'mutation_authorized': False,
            'native_payback_proven': False}
