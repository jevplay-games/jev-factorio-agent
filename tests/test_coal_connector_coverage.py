"""Exact paid route coverage in the read-only native projection."""
from copy import deepcopy

import pytest

from jev_factorio.coal_economic_observation import (
    NativeEconomicsUnavailable, UNIT_QUALIFICATION, decode,
)
from test_coal_native_evidence import example


@pytest.fixture
def paid_route():
    raw, bundle = example()
    receipt = 'a' * 64
    roles = {row['role']: row['unit'] for row in raw['registry']}
    route = {'id': receipt, 'source': 'utility:boiler', 'target': 'utility:engine',
             'source_unit': roles['utility:boiler'], 'target_unit': roles['utility:engine'],
             'kind': 'pipe', 'fluid': 'steam', 'actor_unit': raw['epoch']['actor_unit'],
             'session_id': raw['epoch']['session_id'], 'surface_index': raw['epoch']['surface_index'],
             'force_index': raw['epoch']['force_index'], 'state': 'complete', 'owned': True,
             'paid': 2, 'cell_count': 2}
    bindings = {}
    for index in (1, 2):
        role = f'connector:{receipt}:{index}'
        position = {'x': 100.5 + index, 'y': 200.5}
        raw['registry'].append({'role': role, 'unit': 9000 + index, 'name': 'pipe',
            'quality': 'normal', 'surface_index': 1, 'force_index': 1, 'position': position,
            'bounds': {'left_top': {'x': position['x'] - .4, 'y': 200.1},
                       'right_bottom': {'x': position['x'] + .4, 'y': 200.9}}})
        bindings[role] = {'unit': 9000 + index, 'name': 'pipe', 'position': deepcopy(position)}
    raw['registry'].sort(key=lambda row: row['role'])
    raw['connector_routes'] = [route]
    return raw, bundle, bindings, {receipt: deepcopy(route)}


def bound(raw, bundle, bindings, routes):
    return decode(raw, expected_epoch=deepcopy(raw['epoch']), expected_bundle=bundle,
                  unit_qualification=UNIT_QUALIFICATION, expected_connectors=bindings,
                  expected_routes=routes)


def test_valid_route_and_empty_ledger(paid_route):
    assert bound(*paid_route).mutation_authorized is False
    raw, bundle = example()
    assert bound(raw, bundle, {}, {}).mutation_authorized is False


def test_valid_pole_route(paid_route):
    raw, bundle, bindings, routes = paid_route
    raw['connector_routes'][0]['kind'] = 'small-electric-pole'
    next(iter(routes.values()))['kind'] = 'small-electric-pole'
    for row in raw['registry']:
        if row['role'] in bindings:
            row['name'] = bindings[row['role']]['name'] = 'small-electric-pole'
    assert bound(raw, bundle, bindings, routes).mutation_authorized is False


@pytest.mark.parametrize('case', ['orphan', 'skipped_index', 'wrong_kind'])
def test_rejects_matching_registry_and_binding_that_do_not_cover_route(paid_route, case):
    raw, bundle, bindings, routes = paid_route
    role = next(iter(bindings))
    entry = next(row for row in raw['registry'] if row['role'] == role)
    if case == 'orphan':
        entry = deepcopy(entry)
        entry['role'] = 'connector:' + 'b' * 64 + ':1'
        entry['unit'] = 9990
        raw['registry'].append(entry)
        bindings[entry['role']] = {'unit': entry['unit'], 'name': entry['name'],
                                   'position': deepcopy(entry['position'])}
    elif case == 'skipped_index':
        replacement = role.rsplit(':', 1)[0] + ':3'
        entry['role'] = replacement
        bindings[replacement] = bindings.pop(role)
    else:
        entry['name'] = bindings[role]['name'] = 'small-electric-pole'
    raw['registry'].sort(key=lambda row: row['role'])
    before = deepcopy((raw, bundle, bindings, routes))
    with pytest.raises(NativeEconomicsUnavailable):
        bound(raw, bundle, bindings, routes)
    assert (raw, bundle, bindings, routes) == before


def test_rejects_boolean_in_checkpoint_route_only(paid_route):
    raw, bundle, bindings, routes = paid_route
    next(iter(routes.values()))['surface_index'] = True
    with pytest.raises(NativeEconomicsUnavailable):
        bound(raw, bundle, bindings, routes)


@pytest.mark.parametrize('field', ['actor_unit', 'surface_index', 'force_index'])
def test_rejects_boolean_route_identity_even_if_checkpoint_matches(paid_route, field):
    raw, bundle, bindings, routes = paid_route
    raw['connector_routes'][0][field] = True
    routes[raw['connector_routes'][0]['id']][field] = True
    # Actor unit is not one in the fixture; make it equal under Python's bool/int comparison.
    if field == 'actor_unit':
        raw['epoch']['actor_unit'] = 1
        raw['material_scope']['actor_unit'] = 1
    with pytest.raises(NativeEconomicsUnavailable):
        bound(raw, bundle, bindings, routes)
