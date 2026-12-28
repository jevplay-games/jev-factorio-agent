"""Receiver ownership identities are exact, bounded and unique per role."""
from copy import deepcopy

import pytest

from jev_factorio.backends.native_input_capacity import decode
from test_native_input_capacity import catalog, payload, raw, sample
from test_atomic_observation import setup


ROLE = 'recipe:iron-plate'
OTHER = 'recipe:copper-plate'
MAX_UNIT = 2**53 - 1


def set_units(snapshot, candidate, unit):
    snapshot['factory']['entities'][ROLE]['unit_number'] = unit
    snapshot['factory']['production_sites']['sources'][ROLE]['source_unit'] = unit
    candidate['receivers'][ROLE]['unit_number'] = unit


@pytest.mark.parametrize('field', ['receiver', 'entity', 'source'])
@pytest.mark.parametrize('bad', [True, 1.0, 0, -1, 2**53])
def test_rejects_non_native_or_out_of_range_unit_at_each_boundary(field, bad):
    snapshot = sample()
    candidate = payload(snapshot)
    # Boolean and float substitutions must compare equal to the valid value.
    set_units(snapshot, candidate, 1 if bad in (True, 1.0) else bad)
    if field == 'receiver':
        candidate['receivers'][ROLE]['unit_number'] = bad
    elif field == 'entity':
        snapshot['factory']['entities'][ROLE]['unit_number'] = bad
    else:
        snapshot['factory']['production_sites']['sources'][ROLE]['source_unit'] = bad
    with pytest.raises(ValueError):
        decode(raw(candidate), snapshot, catalog())


@pytest.mark.parametrize('unit', [1, MAX_UNIT])
def test_accepts_positive_unit_range_boundaries(unit):
    snapshot = sample()
    candidate = payload(snapshot)
    set_units(snapshot, candidate, unit)
    assert decode(raw(candidate), snapshot, catalog())['receivers'][ROLE]['unit_number'] == unit


def add_second_receiver(snapshot, candidate, unit):
    factory = snapshot['factory']
    factory['entities'][OTHER] = deepcopy(factory['entities'][ROLE])
    factory['entities'][OTHER]['unit_number'] = unit
    factory['production_sites']['sources'][OTHER] = {'state': 'owned', 'source_unit': unit}
    candidate['receivers'][OTHER] = deepcopy(candidate['receivers'][ROLE])
    candidate['receivers'][OTHER]['unit_number'] = unit
    candidate['eligible_count'] = 2


def test_two_distinct_owned_receivers_are_accepted():
    snapshot = sample()
    candidate = payload(snapshot)
    add_second_receiver(snapshot, candidate, 2548)
    result = decode(raw(candidate), snapshot, catalog())
    assert set(result['receivers']) == {ROLE, OTHER}
    assert result['receivers'][OTHER]['items'] == {'coal': 48, 'iron-ore': 50}


def test_duplicate_owned_unit_across_complete_roles_is_rejected():
    snapshot = sample()
    candidate = payload(snapshot)
    add_second_receiver(snapshot, candidate, 2547)
    with pytest.raises(ValueError):
        decode(raw(candidate), snapshot, catalog())


@pytest.mark.parametrize('invalid', ['receiver_float', 'receiver_oversized', 'source_float', 'duplicate'])
def test_invalid_optional_ownership_preserves_atomic_observation(monkeypatch, invalid):
    backend, native, primary, calls = setup(monkeypatch)
    native.catalog.machines = {'stone-furnace': {'burner': True}}
    primary['factory']['entities'] = {ROLE: {
        'name': 'stone-furnace', 'unit_number': 2547,
        'position': {'x': 1, 'y': 2}, 'fuel': {'coal': 2},
    }}
    primary['factory']['production_sites'] = {
        'protocol': 1, 'session_id': 'atomic-fixture', 'tick': 10,
        'sources': {ROLE: {'state': 'owned', 'source_unit': 2547}},
    }
    sidecar = {
        'schema': 1, 'tick': 10, 'session_id': 'atomic-fixture',
        'actor_unit': 17, 'surface_index': 1, 'force_index': 2,
        'actor_inventory': {'coal': 8}, 'complete': True,
        'eligible_count': 1, 'item_count': 1,
        'receivers': {ROLE: {
            'unit_number': 2547, 'name': 'stone-furnace', 'type': 'furnace',
            'burner': True, 'surface_index': 1, 'force_index': 2,
            'items': {'coal': {'inventory': 'fuel', 'actor_count': 8,
                               'insertable_count': 48, 'method': 'get_insertable_count'}},
        }},
    }
    if invalid == 'receiver_float':
        sidecar['receivers'][ROLE]['unit_number'] = 2547.0
    elif invalid == 'receiver_oversized':
        sidecar['receivers'][ROLE]['unit_number'] = 2**53
    elif invalid == 'source_float':
        primary['factory']['production_sites']['sources'][ROLE]['source_unit'] = 2547.0
    else:
        add_second_receiver(primary, sidecar, 2547)
    primary['_receiver_input_capacity_payload'] = sidecar
    state = backend.observe()
    assert state._receiver_input_capacity is None
    assert state.tick == 10 and state.session_id == 'atomic-fixture'
    assert state.inventory == {'coal': 8} and state.player_position == (3, 4)
    assert len(calls) == 1 and calls[0].count('observation_snapshot_v2(') == 1
