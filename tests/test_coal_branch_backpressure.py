"""Asymmetric coal observations with modeled API state, not Factorio physics."""

from coal_supply_fixtures import plain
from test_coal_supply_lua import runtime


def test_paid_branches_keep_evidence_separate_through_reversed_backpressure():
    lua = runtime()
    lua.execute('result=coal_all(); burner1.fuel.capacity=4')
    paid = lua.eval('paid_calls')
    initial = plain(lua.globals().result)
    sources = initial['coal_supply']['sources']
    routes = initial['solid_routes']['routes']
    identities = {}
    receipts = set()
    units = set()
    for target in ('alpha', 'beta'):
        source = sources[target]
        route = routes[source['route']]
        assert source['state'] == 'ready' and route['topology']
        assert set(source['parts']) == {'chest', 'drill'}
        assert len(route['parts']) == len(route['steps'])
        for family, parts in (('source', source['parts']), ('route', route['parts'])):
            for name, part in parts.items():
                assert part['paid'] == 1
                assert part['unit_number'] not in units
                assert part['receipt'] and part['receipt'] not in receipts
                units.add(part['unit_number'])
                receipts.add(part['receipt'])
                identities[target, family, name] = part
    assert paid == len(identities)

    def observe():
        result = plain(lua.eval('campaign.observe()'))
        assert lua.eval('paid_calls') == paid
        for target in ('alpha', 'beta'):
            source = result['coal_supply']['sources'][target]
            route = result['solid_routes']['routes'][source['route']]
            assert source['state'] == 'ready' and route['topology']
            for family, parts in (('source', source['parts']), ('route', route['parts'])):
                expected = {name: part for (t, f, name), part in identities.items()
                            if t == target and f == family}
                assert parts == expected
            assert source['flow']['drill_unit'] == source['parts']['drill']['unit_number']
            assert source['flow']['chest_unit'] == source['parts']['chest']['unit_number']
            assert source['flow']['target_unit'] == source['target']['unit_number']
            assert route['flow']['received'] == source['flow']['delivered_lower']
        return result['coal_supply']['sources']

    def pulse(ore, burner):
        lua.execute(f'{ore}.amount={ore}.amount-2; '
                    f'{burner}.fuel.values.coal={burner}.fuel.values.coal+1; '
                    'game.tick=game.tick+60')
        return observe()

    # Alpha is full; only beta's source and fuel inventory change for three ticks.
    for sample in range(1, 4):
        rows = pulse('ore2', 'burner2')
        assert rows['alpha']['reason'] == 'backpressure'
        assert (rows['alpha']['flow']['mined'], rows['alpha']['flow']['delivered_lower'],
                rows['alpha']['flow']['positive_samples']) == (0, 0, 0)
        assert (rows['beta']['flow']['mined'], rows['beta']['flow']['delivered_lower'],
                rows['beta']['flow']['positive_samples']) == (2 * sample, 2 * sample - 1, sample)
    assert observe() == rows  # Repeated observation at the same tick adds no evidence.

    # Give alpha room and observe a fresh delivery before blocking beta.
    lua.execute('burner1.fuel.capacity=200')
    rows = pulse('ore1', 'burner1')
    assert rows['alpha']['reason'] == 'observing_flow'
    assert (rows['alpha']['flow']['mined'], rows['alpha']['flow']['delivered_lower'],
            rows['alpha']['flow']['positive_samples']) == (2, 1, 1)
    beta_flow = rows['beta']['flow']
    lua.execute('burner2.fuel.capacity=burner2.fuel.values.coal')
    for sample in range(1, 4):
        rows = pulse('ore1', 'burner1')
        assert rows['beta']['reason'] == 'backpressure'
        for key in ('mined', 'delivered_lower', 'positive_samples', 'last_positive_tick'):
            assert rows['beta']['flow'][key] == beta_flow[key]
        assert (rows['alpha']['flow']['mined'], rows['alpha']['flow']['delivered_lower'],
                rows['alpha']['flow']['positive_samples']) == (2 + 2 * sample, 1 + 2 * sample, 1 + sample)
    assert observe() == rows

    # Restore beta and require new evidence from its own source.
    lua.execute('burner2.fuel.capacity=200')
    rows = pulse('ore2', 'burner2')
    assert rows['beta']['reason'] == 'observing_flow'
    assert (rows['beta']['flow']['mined'], rows['beta']['flow']['delivered_lower'],
            rows['beta']['flow']['positive_samples']) == (8, 7, 4)
    assert rows['alpha']['flow']['delivered_lower'] == 7
