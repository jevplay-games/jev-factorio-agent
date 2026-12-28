"""Same-cell service deduplicates transfers by observed native unit."""
from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.service_visits import service_visit
from test_demand_service import visit_fixture
from test_phase2_automation import lab_fixture
from test_output_buffer_integration import setup
from jev_factorio.planning.output_buffers import OutputBufferPlanner


def alias_source(state, row, *, coal=1):
    source = row['source']
    alias = 'alias:furnace'
    state.factory['entities'][alias] = deepcopy(state.factory['entities'][source])
    state.factory['entities'][alias]['fuel'] = {'coal': coal}
    row['parts']['alias'] = {'role': alias, 'unit_number': 17}
    return alias


def test_alias_fuel_is_paid_once_with_reservations_and_receipts():
    state, data, row, planner, first = visit_fixture()
    alias_source(state, row)
    state.inventory['coal'] = 100
    planner.ledger = SupplyLedger.capture(state, data, reserved={'coal': 15, 'iron-ore': 3})
    visit = service_visit(planner, first, max_steps=4)
    assert visit.steps[0] == first.steps[0]
    assert [(s.action, s.parameters['item'], s.parameters['quantity']) for s in visit.steps] == [
        ('factory_extract', 'iron-plate', 20), ('factory_insert', 'coal', 49),
        ('factory_insert', 'iron-ore', 17)]
    assert len({s.parameters['receipt'] for s in visit.steps}) == 3
    summary = visit.materials['service_visit']
    assert summary['unit_numbers'] == [18, 17, 17]
    assert summary['paid_stock_now'] == {'coal': 85, 'iron-ore': 17}
    assert summary['steps'] == 3


def test_selected_alias_fuel_step_is_preserved_and_not_repeated():
    state, data, row, planner, _ = visit_fixture()
    alias = alias_source(state, row)
    first = planner._transfer(alias, 'coal', 2)
    visit = service_visit(planner, first, max_steps=4)
    assert visit.steps[0] == first.steps[0]
    assert [(s.parameters['item'], s.parameters['quantity']) for s in visit.steps] == [
        ('coal', 2), ('iron-ore', 20), ('iron-plate', 20)]
    assert visit.materials['service_visit']['unit_numbers'] == [17, 17, 18]


def test_alias_refill_is_deduplicated_and_capped_by_observed_capacity():
    state, _, row, planner, first = visit_fixture()
    alias = alias_source(state, row)
    for role in (alias, row['source']):
        state.factory['entities'][role]['fuel_insertable'] = {'coal': 3}
    visit = service_visit(planner, first, max_steps=4)
    coal = [step for step in visit.steps if step.parameters['item'] == 'coal']
    assert visit.steps[0] == first.steps[0]
    assert len(coal) == 1
    assert coal[0].parameters['quantity'] == 3
    assert coal[0].costs == {'coal': 3}


@pytest.mark.parametrize('invalid', ['conflicting_fuel', 'missing_unit', 'conflicting_unit'])
def test_ambiguous_alias_fuel_is_not_appended(invalid):
    state, data, row, planner, first = visit_fixture()
    alias = alias_source(state, row, coal=4 if invalid == 'conflicting_fuel' else 1)
    if invalid == 'missing_unit':
        state.factory['entities'][alias]['unit_number'] = None
    if invalid == 'conflicting_unit':
        row['parts']['alias']['unit_number'] = 44
    visit = service_visit(planner, first, max_steps=4)
    assert visit.steps[0] == first.steps[0]
    assert [s.parameters['item'] for s in visit.steps] == ['iron-plate', 'iron-ore']
    assert visit.materials['service_visit']['paid_stock_now'] == {'iron-ore': 20}


def test_distinct_burners_are_both_serviced_from_unreserved_stock():
    state, data, row, planner, first = visit_fixture()
    state.inventory['coal'] = 60
    state.factory['entities'][row['parts']['inserter']['role']]['fuel'] = {'coal': 1}
    planner.ledger = SupplyLedger.capture(state, data, reserved={'coal': 5})
    visit = service_visit(planner, first, max_steps=4)
    assert visit.steps[0] == first.steps[0]
    coal = [s for s in visit.steps if s.parameters['item'] == 'coal']
    assert [(s.parameters['role'], s.parameters['quantity']) for s in coal] == [
        (row['parts']['inserter']['role'], 4), (row['source'], 49)]
    assert len({s.parameters['receipt'] for s in visit.steps}) == len(visit.steps)
    assert visit.materials['service_visit']['unit_numbers'] == [18, 19, 17, 17]
    assert visit.materials['service_visit']['paid_stock_now'] == {'coal': 55, 'iron-ore': 20}


def test_different_science_packs_remain_distinct_on_one_unit():
    _, _, planner, first = lab_fixture()
    visit = service_visit(planner, first)
    assert visit.steps[0] == first.steps[0]
    assert [s.parameters['item'] for s in visit.steps] == ['red', 'green']
    assert visit.materials['service_visit']['unit_numbers'] == [17, 17]
    assert len({s.parameters['receipt'] for s in visit.steps}) == 2


def test_extract_and_insert_same_item_on_same_unit_are_distinct():
    state, _, row, planner, _ = visit_fixture()
    alias = alias_source(state, row)
    state.factory['entities'][alias]['output'] = {'coal': 2}
    first = planner._transfer(alias, 'coal', 2, extracting=True)
    visit = service_visit(planner, first, max_steps=4)
    assert visit.steps[0] == first.steps[0]
    assert [(s.action, s.parameters['item']) for s in visit.steps[:2]] == [
        ('factory_extract', 'coal'), ('factory_insert', 'coal')]
    assert visit.steps[1].parameters['quantity'] == 49
    assert visit.steps[0].parameters['receipt'] != visit.steps[1].parameters['receipt']
    assert visit.materials['service_visit']['unit_numbers'][:2] == [17, 17]


def test_selected_fuel_survives_conflicting_alias_readings():
    state, _, row, planner, _ = visit_fixture()
    alias = alias_source(state, row, coal=4)
    first = planner._transfer(alias, 'coal', 1)
    visit = service_visit(planner, first, max_steps=4)
    assert visit.steps[0] == first.steps[0]
    assert [s.parameters['item'] for s in visit.steps].count('coal') == 1


def test_missing_selected_identity_disables_optional_fuel_without_losing_first():
    state, _, row, planner, first = visit_fixture()
    del state.factory['entities'][row['chest_role']]['unit_number']
    visit = service_visit(planner, first, max_steps=4)
    assert visit == first


def test_unbuilt_buffer_does_not_block_direct_pickup_refuel():
    state, data, row = setup(False)
    state.factory['entities'][row['source']].update(
        output={'iron-plate': 20}, fuel={'coal': 1})
    planner = OutputBufferPlanner(data, state, 'rocket_launch')
    first = planner._need('iron-plate', 20)
    visit = service_visit(planner, first)
    assert visit.steps[0] == first.steps[0]
    assert [(s.parameters['role'], s.parameters['item'], s.parameters['quantity'])
            for s in visit.steps] == [(row['source'], 'iron-plate', 20),
                                     (row['source'], 'coal', 5)]


@pytest.mark.parametrize('duplicate_role', ['source', 'inserter'])
@pytest.mark.parametrize('conflict_first', [False, True])
def test_conflicting_repeated_role_does_not_append_fuel(duplicate_role, conflict_first):
    state, _, row, planner, first = visit_fixture()
    role = row['source'] if duplicate_role == 'source' else row['parts']['inserter']['role']
    row['parts']['duplicate'] = {'role': role, 'unit_number': 44}
    if conflict_first:
        row['parts'] = {'duplicate': row['parts']['duplicate'],
                        **{key: part for key, part in row['parts'].items() if key != 'duplicate'}}
    visit = service_visit(planner, first, max_steps=4)
    assert visit.steps[0] == first.steps[0]
    assert [s.parameters['item'] for s in visit.steps] == ['iron-plate', 'iron-ore']


@pytest.mark.parametrize('max_steps', [1, 2])
def test_full_visit_reports_budget_even_without_lab_unit(max_steps):
    state, _, planner, first = lab_fixture()
    state._campaign_diagnostics = True
    del state.factory['entities']['utility:lab']['unit_number']
    visit = service_visit(planner, first, max_steps=max_steps)
    assert visit.steps[0] == first.steps[0]
    summary = visit.materials['service_visit']
    assert summary['unit_numbers'] == [None] * max_steps
    assert summary['step_budget_exhausted'] is True
