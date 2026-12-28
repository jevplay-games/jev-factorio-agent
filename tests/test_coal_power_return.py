"""Outage and recovery accounting against the modeled Lua API, not game physics."""

import pytest
from lupa.lua52 import LuaError

from test_coal_supply_lua import runtime


TARGETS = ("alpha", "beta")


def observe(lua):
    return lua.eval('campaign.observe().coal_supply.sources')


def ownership(lua):
    """Capture every paid source and corridor component, including its entity."""
    result = {}
    for target in TARGETS:
        row = lua.eval(f'storage.coal_supply.rows.{target}')
        cell = lua.eval(f'coal_corridor("{target}")')
        for family, parts in (("source", row['parts']), ("route", cell['parts'])):
            for name, part in parts.items():
                result[(target, family, name)] = (
                    part['role'], part['unit_number'], part['entity']['unit_number'],
                    part['receipt'], part['paid'],
                )
        result[(target, 'target')] = row['target']['unit_number']
    return result


def set_power(lua, enabled):
    lua.globals().enabled = enabled
    lua.execute('''
        for i,target in ipairs({"alpha", "beta"}) do
            local row=storage.coal_supply.rows[target]
            local cell=coal_corridor(target)
            for _,e in ipairs({i==1 and witness1 or witness2, row.parts.drill.entity,
                               cell.parts.send.entity, cell.parts.receive.entity}) do
                if not enabled then e.saved_energy=e.energy; e.energy=0
                else e.energy=e.saved_energy; e.saved_energy=nil end
            end
        end
    ''')


def flow(row):
    f = row['flow']
    return {key: f[key] for key in (
        'mined', 'delivered_lower', 'positive_samples', 'manual_inserted',
        'burned_lower_joules', 'target_fuel_joules',
    )}


def test_outage_manual_refill_and_power_return_against_powered_control():
    outage, control = runtime(), runtime()
    for lua in (outage, control):
        lua.execute('coal_all(); coal_pulse(); coal_pulse(); coal_pulse()')
    identities = ownership(outage)
    payments = outage.eval('paid_calls')
    baseline = {target: flow(observe(outage)[target]) for target in TARGETS}
    assert all(f['positive_samples'] == 3 and f['delivered_lower'] == 5
               for f in baseline.values())

    set_power(outage, False)
    for interval in range(3):
        if interval == 1:
            outage.execute('campaign.transfer("alpha", "coal", 3, "manual:outage", false)')
        outage.execute('game.tick=game.tick+60')
        control.execute('coal_pulse()')
        rows, control_rows = observe(outage), observe(control)
        for target in TARGETS:
            assert control_rows[target]['power']['energized']
            assert flow(control_rows[target])['positive_samples'] == 4 + interval
            row, before = rows[target], baseline[target]
            assert row['state'] == 'ready' and row['reason'] == 'no_power'
            assert not row['power']['energized']
            current = flow(row)
            assert current['mined'] == before['mined']
            assert current['delivered_lower'] == before['delivered_lower']
            assert current['positive_samples'] == before['positive_samples']
            assert current['burned_lower_joules'] == before['burned_lower_joules']
            manual = 3 if target == 'alpha' and interval >= 1 else 0
            assert current['manual_inserted'] == manual
            assert current['target_fuel_joules'] == before['target_fuel_joules'] + manual * 4_000_000
        assert ownership(outage) == identities
        assert outage.eval('paid_calls') == payments

    assert outage.eval('stock.coal') == control.eval('stock.coal') - 3
    assert outage.eval('campaign.receipts["manual:outage"].quantity') == 3
    with pytest.raises(LuaError):
        outage.execute('campaign.transfer("alpha", "coal", 3, "manual:outage", false)')
    assert outage.eval('stock.coal') == control.eval('stock.coal') - 3
    set_power(outage, True)
    for interval in range(3):
        outage.execute('coal_pulse()')
        control.execute('coal_pulse()')
        rows, control_rows = observe(outage), observe(control)
        for target in TARGETS:
            assert flow(rows[target])['positive_samples'] == 4 + interval
            assert flow(control_rows[target])['positive_samples'] == 7 + interval
            assert control_rows[target]['power']['energized']
            assert rows[target]['state'] == 'ready'
            assert rows[target]['power']['energized']
            assert rows[target]['reason'] == 'observing_flow'
        assert ownership(outage) == identities
        assert outage.eval('paid_calls') == payments

    recovered, powered = observe(outage), observe(control)
    for target in TARGETS:
        actual, reference = flow(recovered[target]), flow(powered[target])
        assert (actual['mined'], actual['delivered_lower'], actual['positive_samples']) == (12, 11, 6)
        assert (reference['mined'], reference['delivered_lower'], reference['positive_samples']) == (18, 17, 9)
        assert actual['manual_inserted'] == (3 if target == 'alpha' else 0)
        assert reference['manual_inserted'] == 0
        assert actual['burned_lower_joules'] == 20_000_000
        assert reference['burned_lower_joules'] == 32_000_000
    assert outage.eval('ore1.amount') == outage.eval('ore2.amount') == 988
    assert control.eval('ore1.amount') == control.eval('ore2.amount') == 982
    assert outage.eval('burner1.fuel.values.coal') == control.eval('burner1.fuel.values.coal') == 13
    assert outage.eval('burner2.fuel.values.coal') == 10
    assert control.eval('burner2.fuel.values.coal') == 13


def test_lost_manual_receipt_stays_ambiguous_after_power_returns():
    lua = runtime()
    lua.execute('coal_all(); coal_pulse(); coal_pulse(); coal_pulse()')
    identities, payments = ownership(lua), lua.eval('paid_calls')
    set_power(lua, False)
    lua.execute('lose_manual_receipt=true')
    with pytest.raises(LuaError, match='lost manual acknowledgement'):
        lua.execute('campaign.transfer("alpha", "coal", 3, "manual:lost-outage", false)')
    lua.execute('lose_manual_receipt=false')
    for _ in range(3):
        lua.execute('game.tick=game.tick+60')
        rows = observe(lua)
        assert rows['alpha']['state'] == 'fault'
        assert rows['alpha']['reason'] == 'identity_topology_or_balance_mismatch'
        assert rows['alpha']['manual_pending']['phase'] == 'dispatching'
        assert not list(rows['alpha']['flow'].items())
        assert rows['beta']['reason'] == 'no_power'
        assert flow(rows['beta'])['positive_samples'] == 3
    set_power(lua, True)
    for _ in range(3):
        lua.execute('coal_pulse()')
        rows = observe(lua)
        assert rows['alpha']['state'] == 'fault'
        assert rows['alpha']['reason'] == 'identity_topology_or_balance_mismatch'
        assert rows['alpha']['manual_pending']['phase'] == 'dispatching'
        assert not list(rows['alpha']['flow'].items())
        assert rows['beta']['state'] == 'ready'
        assert rows['beta']['power']['energized']
    assert flow(rows['beta'])['positive_samples'] == 6
    assert lua.eval('storage.coal_supply.rows.alpha.manual_total') == 0
    assert lua.eval('campaign.receipts["manual:lost-outage"] == nil')
    assert lua.eval('burner1.fuel.values.coal') == 13
    assert lua.eval('stock.coal') == 97
    with pytest.raises(LuaError):
        lua.execute('campaign.transfer("alpha", "coal", 3, "manual:lost-outage", false)')
    assert lua.eval('stock.coal') == 97
    assert ownership(lua) == identities
    assert lua.eval('paid_calls') == payments
