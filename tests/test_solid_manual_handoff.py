"""Exercise one paid corridor across the manual-to-conveyor handoff."""
import pytest

from jev_factorio import solid_routes as routes
from test_solid_route_wire import wire


@pytest.mark.parametrize('empty_arrays', [False, True])
def test_manual_service_hands_off_to_paid_sender(empty_arrays):
    factory, state, lua, _ = wire(empty_arrays)

    def observe():
        factory.observe(state)
        return next(iter(routes.routes(state).values()))

    def transfer(action, role, item, receipt, allowed):
        parameters = {'role': role, 'item': item}
        assert routes.permits(action, parameters, state) is allowed
        lua.globals().transfer_role = role
        lua.globals().transfer_item = item
        lua.globals().transfer_receipt = receipt
        lua.globals().transfer_extracting = action == 'factory_extract'
        before = lua.globals().transfers
        success = lua.eval('''function()
            expected_transfer_receipt=transfer_receipt
            expected_extracting=transfer_extracting
            return pcall(campaign.transfer,transfer_role,transfer_item,1,
                         transfer_receipt,transfer_extracting)
        end''')()[0]
        assert success is allowed
        assert lua.globals().transfers == before + int(allowed)

    row = observe()
    route, layout = row['route'], row['layout']
    steps = row['steps']
    assert [s['part'] for s in steps] == ['receive', 'belt:2', 'belt:1', 'send']
    for count, step in enumerate(steps[:-1], 1):
        receipt = 'handoff:' + step['part']
        factory.execute(routes.COMMAND, {'route': route, 'layout': layout,
                        'part': step['part'], 'receipt': receipt})
        row = observe()
        assert len(row['parts']) == count and not row['pending']
        assert row['parts'][step['part']]['receipt'] == receipt
        assert lua.globals().paid_calls == count
        assert not routes.flow_complete(route, layout, state)

    source, target, item = row['source']['role'], row['target']['role'], row['item']
    transfer('factory_extract', source, item, 'manual-extract', True)
    transfer('factory_insert', target, item, 'manual-insert', True)
    row = observe()
    assert not row['flow'] and not routes.flow_complete(route, layout, state)
    assert lua.globals().transfers == 2 and lua.globals().paid_calls == 3

    lua.globals().handoff_route = route
    lua.globals().handoff_layout = layout
    lua.execute('''sender={route=handoff_route,layout=handoff_layout,
                          part="send",receipt="handoff:send"}
                   campaign.prepare_solid_route(sender)''')
    row = observe()
    assert row['pending'] == {'part': 'send', 'receipt': 'handoff:send', 'phase': 'prepared'}
    for action, role in [('factory_extract', source), ('factory_insert', target)]:
        transfer(action, role, item, 'pending-' + action, False)
    assert lua.globals().transfers == 2 and lua.globals().paid_calls == 3
    assert len(observe()['parts']) == 3

    lua.execute('campaign.build_solid_route(sender)')
    row = observe()
    assert row['topology'] and not row['pending'] and len(row['parts']) == 4
    assert row['parts']['send']['receipt'] == 'handoff:send'
    assert lua.globals().paid_calls == 4
    assert row['flow']['sent'] == row['flow']['received'] == row['flow']['positive_samples'] == 0
    assert not routes.flow_complete(route, layout, state)
    for action, role in [('factory_extract', source), ('factory_insert', target)]:
        transfer(action, role, item, 'owned-' + action, False)

    lua.execute('target.input.capacity=0;game.tick=game.tick+60')
    row = observe()
    assert row['reason'] == 'backpressure'
    assert row['flow']['sent'] == row['flow']['received'] == row['flow']['positive_samples'] == 0
    assert not routes.flow_complete(route, layout, state)
    for action, role in [('factory_extract', source), ('factory_insert', target)]:
        transfer(action, role, item, 'blocked-' + action, False)
    transfer('factory_insert', target, 'copper-plate', 'other-ingredient', True)
    row = observe()
    assert {part: value['receipt'] for part, value in row['parts'].items()} == {
        step['part']: 'handoff:' + step['part'] for step in steps}
    assert row['flow']['sent'] == row['flow']['received'] == row['flow']['positive_samples'] == 0
    assert lua.globals().transfers == 3 and lua.globals().paid_calls == 4
