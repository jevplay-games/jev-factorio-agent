"""Four distinct synthetic corridors at the Python observation/planner boundary."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as routes
from jev_factorio.backends.solid_routes import validate_intents
from jev_factorio.planning.solid_routes import candidates
from solid_routes_fixtures import fixture, row


def frontier(count=4):
    state = fixture()
    template = deepcopy(row(state))
    entities = deepcopy(state.factory['entities'])
    state.factory['entities'] = {}
    observed = state.factory['solid_routes']
    observed['routes'] = {}
    observed['diagnostics'] = []
    intents = []
    for index in range(count):
        value = deepcopy(template)
        source_unit, target_unit = 5001 + index * 100, 5002 + index * 100
        key = f'solid:{source_unit}:{target_unit}:iron-gear-wheel:input'
        value.update(route=key, layout=f'solid-layout:{index + 1}')
        for endpoint, unit in ((value['source'], source_unit), (value['target'], target_unit)):
            old_role = endpoint['role']
            entity = deepcopy(entities[old_role])
            endpoint['role'] = f'corridor:{index}:{old_role}'
            endpoint['unit_number'] = unit
            endpoint['position']['y'] += index * 10
            for corner in endpoint['bounds'].values():
                corner['y'] += index * 10
            entity.update(unit_number=unit, position=deepcopy(endpoint['position']))
            state.factory['entities'][endpoint['role']] = entity
        for step in value['steps']:
            step['position']['y'] += index * 10
        # The first route needs one more belt, while retaining straight geometry.
        if index == 0:
            target = value['target']
            target['position']['x'] += 1
            for corner in target['bounds'].values():
                corner['x'] += 1
            state.factory['entities'][target['role']]['position'] = deepcopy(target['position'])
            value['steps'][0]['position']['x'] += 1
            value['steps'].insert(1, {'part': 'belt:3', 'name': 'transport-belt',
                                      'position': {'x': 5.5, 'y': .5}, 'direction': 4})
        observed['routes'][key] = value
        if index < 4:
            observed['diagnostics'].append({'intent_index': index + 1, 'state': 'proposed',
                                            'reason': 'ready_layout'})
        intents.append({'source': value['source']['role'], 'target': value['target']['role'],
                        'item': value['item'], 'destination': 'input'})
    state.inventory.update(inserter=2, **{'transport-belt': 3})
    return state, intents


def offered(state, limit=4):
    return [plan.steps[0].parameters['route'] for plan in candidates(state, 'rocket_launch', limit=limit)]


@pytest.mark.parametrize('order', [(0, 1, 2, 3), (3, 2, 1, 0), (2, 0, 3, 1), (1, 3, 0, 2)])
def test_four_candidates_are_sorted_and_limits_count_feasible_routes(order):
    state, intents = frontier()
    rows = state.factory['solid_routes']['routes']
    keys = sorted(rows)
    state.factory['solid_routes']['routes'] = {keys[i]: rows[keys[i]] for i in order}
    assert validate_intents(intents) == intents
    assert len(routes.routes(state)) == 4
    assert offered(state) == keys
    plans = candidates(state, 'rocket_launch')
    assert [plan.steps[0].parameters for plan in plans] == [
        {'route': key, 'layout': rows[key]['layout'], 'part': 'receive',
         'receipt': f'{state.tick}:{key}:receive'} for key in keys
    ]
    assert all(len(plan.steps) == 1 and plan.steps[0].action == routes.COMMAND
               and plan.steps[0].costs == {'inserter': 1} for plan in plans)
    for limit in (1, 2, 3, 4):
        assert offered(state, limit) == keys[:limit]

    state.inventory['transport-belt'] = 2
    assert routes.remaining(rows[keys[0]])['transport-belt'] == 3
    assert all(routes.remaining(rows[key])['transport-belt'] == 2 for key in keys[1:])
    for limit in (1, 2, 3, 4):
        assert offered(state, limit) == keys[1:][:limit]


def test_prepared_route_stops_fresh_offers_and_preserves_paid_prefix():
    state, _ = frontier()
    rows = routes.routes(state)
    keys = sorted(rows)
    value = rows[keys[1]]
    step = value['steps'][0]
    paid = {'role': value['route'] + ':receive', 'receipt': 'paid-receipt',
            'unit_number': 9001, 'paid': 1}
    value['parts']['receive'] = paid
    state.factory['entities'][paid['role']] = {'name': step['name'], 'position': deepcopy(step['position']),
                                              'unit_number': paid['unit_number'], 'energy': 100}
    value.update(state='building', pending={'part': 'belt:2', 'receipt': 'prepared-receipt', 'phase': 'prepared'})
    before = deepcopy(state)
    assert len(routes.routes(state)) == 4
    assert routes.current(value, state)
    for limit in (1, 2, 3, 4):
        assert offered(state, limit) == []
    assert state == before
    assert value['pending']['receipt'] == 'prepared-receipt'
    assert value['parts'] == {'receive': paid}


def test_fifth_valid_corridor_rejected_only_at_cardinality_boundary():
    state, intents = frontier(5)
    rows = state.factory['solid_routes']['routes']
    fifth_key = sorted(rows)[-1]
    fifth = rows.pop(fifth_key)
    assert len(routes.routes(state)) == 4
    assert len(offered(state)) == 4
    routes.validate_row(fifth, fifth_key)
    assert routes.current(fifth, state)
    routes.validate_corridor_reservations({**rows, fifth_key: fifth})
    fifth_state = deepcopy(state)
    fifth_state.factory['solid_routes']['routes'] = {fifth_key: fifth}
    fifth_state.factory['solid_routes']['diagnostics'] = []
    assert offered(fifth_state) == [fifth_key]
    assert validate_intents(intents[4:]) == intents[4:]
    with pytest.raises(ValueError, match='one to four'):
        validate_intents(intents)
    rows[fifth_key] = fifth
    with pytest.raises(ValueError, match='solid-route snapshot'):
        routes.routes(state)
    with pytest.raises(ValueError, match='solid-route snapshot'):
        candidates(state, 'rocket_launch')
