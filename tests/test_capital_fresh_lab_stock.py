"""Exercise fresh capital admission when only the lab's science stock changes."""

import pytest

from test_capital_fresh_demand import ChangingBackend
from test_capital_investments import ITEM, make_loop, scenario, wait


@pytest.mark.parametrize(
    'lab_stock,should_craft',
    [
        pytest.param(20, True, id='unchanged'),
        pytest.param(100, True, id='partially-replenished'),
        pytest.param(200, False, id='research-covered'),
    ],
)
def test_fresh_lab_stock_controls_capital_kit_dispatch(tmp_path, lab_stock, should_craft):
    data, state = scenario()

    def replenish_lab(current):
        commitment = loop.memory.capital_investment
        assert commitment is not None
        assert commitment['unpaid'] is True
        assert commitment['stage'] == 'kit'
        spec = commitment['spec']
        assert spec['item'] == ITEM
        assert spec['queue_ticks'] > spec['investment_ticks']
        assert backend.calls == []
        lab_input = current.factory['entities']['utility:lab']['input']
        # The active research needs 200 packs and begins with 20 in the lab.
        assert lab_input['automation-science-pack'] == 20
        lab_input['automation-science-pack'] = lab_stock

    backend = ChangingBackend(data, state, replenish_lab)
    loop = make_loop(backend, tmp_path / 'campaign.json', primary=lambda s: wait(data, s))
    record = loop.step()
    assert backend.observations >= 2

    if should_craft:
        assert backend.calls == [('factory_craft', {'recipe': ITEM, 'batches': 5})]
        assert record['verified']
        assert loop.memory.capital_investment['unpaid'] is False
    else:
        assert backend.calls == []
        assert loop.memory.capital_investment is None
        assert loop.memory.active_plan is None
        assert loop.memory.pending is None
        assert loop.memory.attempt is None
        assert loop.memory.reservations == {}
        assert any(
            event['kind'] == 'capital_abandoned' and event.get('reason') == 'fresh_demand_changed'
            for event in loop.memory.history
        )
