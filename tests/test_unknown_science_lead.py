"""Unknown refill timing must not manufacture optional-work slack."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from jev_factorio.planning.catalog import Catalog
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from jev_factorio.planning.scheduling import poll_delay, research_schedule
from test_factory import machine, snapshot
from test_fuel_history import measured_state, FuelHistory
from jev_factorio.planning.fuel_service import service_plan
from jev_factorio.planning.input_routes import InputRoutePlanner

PACK = 'automation-science-pack'


def real_catalog():
    path = Path(__file__).parent / 'fixtures/native061-candidate-local-raw-demand.json'
    data = Catalog.from_dict(json.loads(path.read_text())['catalog'])
    data.technologies['study'] = dict(enabled=True, effects=[], prerequisites=[],
        ingredients=[{'name': PACK, 'amount': 1}], count=100, energy_ticks=3600)
    return data


def scenario():
    state = snapshot(tick=1000, nearby_resources={'coal': 1, 'copper-ore': 1})
    state.factory.update(research='study', research_progress=0)
    state.factory['entities']['utility:lab'] = machine('lab', unit_number=900, input={PACK: 15})
    state.factory['entities']['recipe:iron-plate'] = machine(recipe='iron-plate')
    state.factory['entities']['recipe:copper-plate'] = machine(recipe='copper-plate', unit_number=19)
    return state, real_catalog()


@pytest.mark.parametrize('missing', ['ore', 'production'])
def test_unknown_lead_keeps_coverage_but_not_deadline(missing):
    state, data = scenario()
    if missing == 'production':
        state.nearby_resources['iron-ore'] = 1
        del state.factory['entities']['recipe:iron-plate']
    row = research_schedule(state, data)[0]
    assert row['amount'] == 5 and row['coverage_ticks'] == 54000
    assert row['lead_ticks'] is None and row['deadline_tick'] is None
    assert not row['due']
    assert research_schedule(state, data, early=True)[0]['due']
    state.factory['entities']['utility:lab']['input'][PACK] = 5
    assert research_schedule(state, data)[0]['due']


def test_carried_packs_and_measured_lead_produce_known_deadlines():
    state, data = scenario()
    state.inventory[PACK] = 5
    row = research_schedule(state, data)[0]
    assert 0 < row['lead_ticks'] < row['coverage_ticks']
    assert row['deadline_tick'] == state.tick + int(row['coverage_ticks'] - row['lead_ticks'] - 600)
    state.inventory.clear()
    state._lead_time_supply = True
    state._measured_replenishment = {PACK: dict(schema=1, session_id=state.session_id,
        samples=1, lead_ticks=1200, observed_tick=state.tick,
        basis='demand_to_verified_lab_receipt')}
    row = research_schedule(state, data)[0]
    assert row['lead_ticks'] == 1200 and row['deadline_tick'] == state.tick + 52200


def test_fully_supplied_has_zero_lead_and_existing_deadline():
    state, data = scenario()
    state.factory['entities']['utility:lab']['input'][PACK] = 100
    row = research_schedule(state, data)[0]
    assert row['amount'] == 0 and row['lead_ticks'] == 0 and not row['due']
    assert row['deadline_tick'] == state.tick + 100 * 3600 - 600


def test_unknown_deadline_order_and_wait_heartbeat_remain_bounded():
    state, data = scenario()
    data.technologies['study']['ingredients'].append({'name': 'logistic-science-pack', 'amount': 1})
    state.factory['entities']['utility:lab']['input']['logistic-science-pack'] = 15
    state.inventory['logistic-science-pack'] = 5
    rows = research_schedule(state, data)
    assert rows[0]['item'] == PACK and rows[0]['deadline_tick'] is None
    assert rows[1]['deadline_tick'] > state.tick
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    wait = planner._wait('research_progress', 'study', 0.001, timeout=3600, identity='study:epoch')
    schedule = wait.materials['scheduling']
    assert state.tick < schedule['next_check_tick'] <= state.tick + 1800
    loop = SimpleNamespace(tick_seconds=2, factory_scheduling='ready-work',
        memory=SimpleNamespace(status='running', last_tick=state.tick,
            pending={'dispatch': 'returned', 'action': 'factory_wait'}, active_plan=wait.to_dict()))
    assert 2 <= poll_delay(loop) <= 15


def test_unknown_refill_suppresses_grouped_fuel_reserve():
    state, _, _ = measured_state()
    state.factory['entities']['utility:boiler'] = machine('boiler', unit_number=901)
    history = FuelHistory()
    for tick, fuel in ((0, 3), (600, 2), (1200, 1)):
        state.tick = tick
        for capability in ('input_routes', 'output_buffers'):
            state.factory[capability]['tick'] = tick
        for role in ('input:drill', 'input:inserter', 'utility:boiler'):
            state.factory['entities'][role]['fuel']['coal'] = fuel
        history.observe(state)
    data = real_catalog()

    def service():
        planner = InputRoutePlanner(data, state, 'rocket_launch')
        return service_plan(planner, 'utility:boiler', 'recipe:iron-plate', (), planner._acquire)

    state.factory['research'] = ''
    baseline = service().materials['fuel_service']
    assert baseline['consumer_count'] > 1 and baseline['reserve'] > 0
    state.factory.update(research='study', research_progress=0)
    state.factory['entities']['utility:lab'] = machine('lab', unit_number=900, input={PACK: 15})
    state.nearby_resources.pop('iron-ore', None)
    row = research_schedule(state, data)[0]
    assert row['coverage_ticks'] == 54000 and row['lead_ticks'] is None
    plan = service()
    assert plan.materials['fuel_service']['reserve'] == 0
    assert plan.materials['fuel_service']['reserve_basis'] == 'science_or_power_deadline_defers_optional_reserve'


def test_reserve_keeps_immediate_quantity_when_extra_packs_have_unknown_lead():
    state, data = scenario()
    state._lead_time_supply = True
    state.inventory[PACK] = 5
    data.technologies['study']['energy_ticks'] = 30

    row = research_schedule(state, data)[0]
    assert row['immediate_amount'] == 5
    assert row['amount'] > row['immediate_amount']
    assert row['due']
    assert row['lead_ticks'] is None and row['deadline_tick'] is None
