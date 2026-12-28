"""Commissioning boundaries through Lua and the Python adapter, using API doubles."""
from copy import deepcopy

import pytest

from jev_factorio import solid_routes as routes
from test_solid_route_wire import build_wire, wire


@pytest.mark.parametrize('empty_arrays', [False, True])
@pytest.mark.parametrize('fuel', [False, True])
@pytest.mark.parametrize('large_delivery', [False, True])
def test_commissioning_time_and_sample_cutoffs(empty_arrays, fuel, large_delivery):
    factory, state, lua, calls = wire(empty_arrays, fuel)
    row = build_wire(factory, state)
    baseline = deepcopy({key: row[key] for key in
                         ('route', 'layout', 'item', 'source', 'target', 'steps', 'parts')})
    paid = lua.globals().paid_calls
    build_calls = sum('storage.campaign.build_solid_route(' in call for call in calls)
    assert paid == build_calls == len(row['steps']) == len(row['parts'])
    assert {part['receipt'] for part in row['parts'].values()} == {
        'wire:' + step['part'] for step in row['steps']
    }
    assert all(part['paid'] == 1 and part['receipt'] == 'wire:' + name
               for name, part in row['parts'].items())
    assert len({part['unit_number'] for part in row['parts'].values()}) == paid
    first = row['flow']['first_tick']
    assert first == state.tick

    def observe(offset, quantity, samples, last_positive, complete, delivery=0):
        lua.globals().next_tick = first + offset
        lua.globals().delivery = delivery
        lua.execute('''
            game.tick=next_tick
            if delivery>0 then
                local cell=select(2,next(storage.solid_routes.cells))
                source.output.values[cell.item]=source.output.values[cell.item]-delivery
                local destination=cell.target.inventory=="fuel" and target.fuel or target.input
                destination.values[cell.item]=(destination.values[cell.item] or 0)+delivery
            end
        ''')
        factory.observe(state)
        observed = next(iter(routes.routes(state).values()))
        assert {key: observed[key] for key in baseline} == baseline
        assert lua.globals().paid_calls == paid
        assert sum('storage.campaign.build_solid_route(' in call for call in calls) == build_calls
        assert routes.current(observed, state) and observed['topology']
        assert observed['state'] == 'ready' and observed['reason'] == 'observing_flow'
        assert state.tick == first + offset
        assert observed['flow'] == {
            'layout': baseline['layout'],
            'source_unit': baseline['source']['unit_number'],
            'target_unit': baseline['target']['unit_number'],
            'method': 'exclusive_fuel_lower_bound' if fuel else 'stoichiometric_balance',
            'first_tick': first,
            'last_tick': first + offset,
            'last_positive_tick': first + last_positive,
            'positive_samples': samples,
            'sent': quantity,
            'received': quantity,
            'unattributed_loss': 0,
        }
        assert routes.flow_complete(observed['route'], observed['layout'], state) is complete

    observe(0, 0, 0, 0, False)
    if large_delivery:
        observe(1, 9, 1, 1, False, delivery=9)
        observe(119, 9, 1, 1, False)
        observe(120, 9, 1, 1, False)
        observe(601, 9, 1, 1, False)
        observe(602, 9, 1, 1, False)
        observe(603, 10, 2, 603, False, delivery=1)
    else:
        observe(1, 1, 1, 1, False, delivery=1)
        observe(60, 2, 2, 60, False, delivery=1)
        observe(119, 3, 3, 119, False, delivery=1)
        observe(120, 3, 3, 119, True)
        observe(719, 3, 3, 119, True)
        observe(720, 3, 3, 119, False)
        observe(721, 4, 4, 721, True, delivery=1)
