"""Offline Lua API-shape fixture evidence; this does not model belt physics."""
from copy import deepcopy

import pytest
from lupa.lua52 import LuaError

from jev_factorio import solid_routes as routes
from test_solid_route_wire import wire


def corridor(belts):
    factory, state, lua, calls = wire()
    # The default fixture has two belts at x=7.5. Move the whole endpoint,
    # and register a second owned pole near the receiving arm for long routes.
    lua.execute(f'''
        local dx={belts}-2
        target.position.x=target.position.x+dx
        target.bounding_box.left_top.x=target.bounding_box.left_top.x+dx
        target.bounding_box.right_bottom.x=target.bounding_box.right_bottom.x+dx
        local end_pole=entity("small-electric-pole","electric-pole",target.position.x-3,3.5,0.2)
        campaign.entities["utility:end-power"]=end_pole
    ''')
    return factory, state, lua, calls


@pytest.mark.parametrize('belts', [1, 24])
def test_wire_extreme_lengths_build_downstream_first(belts):
    factory, state, lua, _ = corridor(belts)
    factory.observe(state)
    row = next(iter(routes.routes(state).values()))
    layout, steps = row['layout'], deepcopy(row['steps'])
    expected = ['receive', *[f'belt:{i}' for i in range(belts, 0, -1)], 'send']
    assert [step['part'] for step in steps] == expected
    initial_belts, initial_arms = lua.globals().stock['transport-belt'], lua.globals().stock['inserter']
    for index, step in enumerate(steps, 1):
        factory.execute(routes.COMMAND, {'route': row['route'], 'layout': layout,
                                       'part': step['part'], 'receipt': 'length:' + step['part']})
        factory.observe(state)
        row = next(iter(routes.routes(state).values()))
        assert row['layout'] == layout and row['steps'] == steps
        assert set(row['parts']) == set(expected[:index])
        assert sum(part['paid'] for part in row['parts'].values()) == index
        assert lua.globals().paid_calls == index
        assert row['parts'][step['part']]['receipt'] == 'length:' + step['part']
        assert lua.globals().stock['transport-belt'] == initial_belts - sum(
            part.startswith('belt:') for part in expected[:index])
        assert lua.globals().stock['inserter'] == initial_arms - sum(
            part in ('receive', 'send') for part in expected[:index])
        for key in ('unit_number', 'role', 'receipt'):
            assert len({part[key] for part in row['parts'].values()}) == index
        assert row['topology'] is (index == len(steps))
        assert not routes.flow_complete(row['route'], layout, state)
    assert lua.globals().stock['transport-belt'] == initial_belts - belts
    assert lua.globals().stock['inserter'] == initial_arms - 2
    assert routes.current(row, state) and row['topology']
    assert not row['flow'] or row['flow']['received'] == 0


@pytest.mark.parametrize('belts', [0, 25])
def test_outside_corridor_bounds_has_no_offer_or_payment(belts):
    factory, state, lua, calls = corridor(belts)
    before = len(calls)
    factory.observe(state)
    assert routes.routes(state) == {}
    assert lua.globals().paid_calls == 0
    assert lua.globals().stock['transport-belt'] == 100
    assert lua.globals().stock['inserter'] == 10
    assert all('build_solid_route' not in call and 'prepare_solid_route' not in call
               for call in calls[before:])


def test_longest_route_rejects_incomplete_kit_without_payment():
    factory, state, lua, calls = corridor(24)
    lua.execute('stock["transport-belt"]=23;stock.inserter=2')
    factory.observe(state)
    row = next(iter(routes.routes(state).values()))
    assert len(row['steps']) == 26
    before = len(calls)
    with pytest.raises(LuaError, match='Incomplete solid construction kit'):
        factory.execute(routes.COMMAND, {'route': row['route'], 'layout': row['layout'],
                                       'part': 'receive', 'receipt': 'length:receive'})
    assert all(call != 'approach' and 'build_solid_route' not in call for call in calls[before:])
    assert lua.globals().paid_calls == 0
    assert lua.globals().stock['transport-belt'] == 23 and lua.globals().stock['inserter'] == 2
    factory.observe(state)
    row = next(iter(routes.routes(state).values()))
    assert row['parts'] == row['pending'] == {} and not row['topology']
