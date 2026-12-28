"""Uninspectable unrelated entities cannot suppress the selected transfer."""
from copy import deepcopy

import pytest

from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.service_policy import ServiceBudget
from jev_factorio.planning.service_visits import service_visit
from test_demand_service import visit_fixture
from test_factory import machine
from test_phase2_automation import lab_fixture


def fixture(kind):
    if kind == 'lab':
        state, data, planner, first = lab_fixture()
        reserved = {'green': 7}
        optional = planner._transfer('utility:lab', 'green', 1).steps[0]
        cell = {'utility:lab'}
    else:
        state, data, row, planner, first = visit_fixture()
        reserved = {'coal': 7, 'iron-ore': 3}
        optional = planner._transfer(row['source'], 'coal', 1).steps[0]
        cell = {row['source'], row['chest_role']} | {part['role'] for part in row['parts'].values()}
    planner.ledger = SupplyLedger.capture(state, data, reserved=reserved)
    return state, planner, first, optional, cell


@pytest.mark.parametrize('kind', ['lab', 'output'])
@pytest.mark.parametrize('role,row', [
    ('other:missing', None),
    ('other:list', []),
    ('other:missing-name', {}),
    ('other:unhashable-name', {'name': []}),
    ('other:unknown-name', {'name': 'unlisted-machine'}),
    (123, {'name': 'stone-furnace', 'crafting': False}),
])
def test_uninspectable_other_entity_preserves_original_and_reservations(kind, role, row):
    state, planner, first, optional, cell = fixture(kind)
    state.factory['entities'][role] = row
    original = deepcopy(first)
    inventory = deepcopy(state.inventory)
    factory = deepcopy(state.factory)
    ledger = deepcopy(planner.ledger)
    budget = ServiceBudget(planner, first.steps[0], cell)
    assert not budget.admit(optional)
    assert budget.summary()['rejections'] == {'other_cell_emergency': 1}
    assert budget.extra_ticks == 0
    visit = service_visit(planner, first)
    assert visit == original
    assert visit.steps[0].parameters['quantity'] == original.steps[0].parameters['quantity']
    assert visit.steps[0].parameters['receipt'] == original.steps[0].parameters['receipt']
    assert state.inventory == inventory and state.factory == factory
    assert planner.ledger == ledger


@pytest.mark.parametrize('kind', ['lab', 'output'])
@pytest.mark.parametrize('other,allowed', [
    (machine('stone-furnace', crafting=False, fuel=None), True),
    (machine('boiler', fuel={'coal': 2}), True),
    (machine('boiler', fuel={'coal': 1}), False),
])
def test_idle_burner_and_boiler_controls(kind, other, allowed):
    state, planner, first, optional, cell = fixture(kind)
    role = 'utility:boiler' if other['name'] == 'boiler' else 'other:idle'
    state.factory['entities'][role] = other
    budget = ServiceBudget(planner, first.steps[0], cell)
    assert budget.admit(optional) is allowed
    visit = service_visit(planner, first)
    assert visit.steps[0] == first.steps[0]
    assert (len(visit.steps) > 1) is allowed
    if allowed and kind == 'lab':
        assert visit.steps[1].parameters['quantity'] == 13
    if allowed and kind == 'output':
        assert next(step for step in visit.steps if step.parameters['item'] == 'coal').costs == {'coal': 43}


@pytest.mark.parametrize('kind', ['lab', 'output'])
def test_native_power_and_output_support_allow_grouping(kind):
    state, planner, first, optional, cell = fixture(kind)
    state.factory['entities'].update({
        'utility:water': machine('offshore-pump'),
        'utility:boiler': machine('boiler', fuel={'coal': 2}),
        'utility:engine': machine('steam-engine'),
        'output-chest:123': machine('wooden-chest'),
        'output-arm:123': machine('burner-inserter', fuel={'coal': 2}),
    })
    if kind == 'output':
        state.factory['entities']['utility:lab'] = machine('lab')
    assert ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert len(service_visit(planner, first).steps) > 1


@pytest.mark.parametrize('role,name', [
    ('utility:boiler', 'unlisted-machine'),
    ('utility:boiler', 'stone-furnace'),
    ('utility:engine', 'unlisted-machine'),
    ('output-arm:123', 'unlisted-machine'),
])
def test_support_role_does_not_authorize_wrong_name(role, name):
    state, planner, first, optional, cell = fixture('lab')
    state.factory['entities'][role] = machine(name, fuel={'coal': 2})
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('prototype', [{}, {'burner': None}, {'burner': 0}])
def test_active_furnace_needs_boolean_burner_evidence(prototype):
    state, planner, first, optional, cell = fixture('lab')
    state.factory['entities']['other:furnace'] = machine('stone-furnace', crafting=True, fuel={})
    planner.catalog.machines['stone-furnace'] = prototype
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert service_visit(planner, first) == first


def test_depleted_output_burner_blocks_grouping():
    state, planner, first, optional, cell = fixture('lab')
    state.factory['entities']['output-arm:123'] = machine('burner-inserter', fuel={})
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)


@pytest.mark.parametrize('role,name,burner', [
    ('input:123:inserter', 'burner-inserter', True),
    ('input:123:drill', 'burner-mining-drill', True),
    ('input:123:belt:1', 'transport-belt', False),
    ('coal:recipe:iron-plate:chest', 'wooden-chest', False),
    ('coal:recipe:iron-plate:drill', 'electric-mining-drill', False),
    ('coal:recipe:iron-plate:send', 'inserter', False),
    ('coal:recipe:iron-plate:receive', 'inserter', False),
    ('coal:recipe:iron-plate:belt:1', 'transport-belt', False),
])
def test_native_route_support_requires_matching_name_and_fuel(role, name, burner):
    state, planner, first, optional, cell = fixture('lab')
    entity = machine(name, fuel={'coal': 2})
    state.factory['entities'][role] = entity
    assert ServiceBudget(planner, first.steps[0], cell).admit(optional)
    if burner:
        entity['fuel'] = {}
        assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)
        entity['fuel'] = {'coal': 2}
    entity['name'] = 'stone-furnace'
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)


@pytest.mark.parametrize('role,row', [
    ('other:missing', None),
    (123, {'name': 'stone-furnace', 'crafting': False}),
])
@pytest.mark.parametrize('diagnostics', [False, True])
def test_ready_work_emergency_preserves_selected_extraction(role, row, diagnostics):
    from jev_factorio.planning.ready_work import ReadyWorkPlanner

    state, data, output, _, first = visit_fixture()
    planner = ReadyWorkPlanner(data, state, 'rocket_launch')
    planner._set_focus('iron-plate', 20)
    planner.ledger = SupplyLedger.capture(state, data, reserved={'coal': 7})
    state.factory['entities'][role] = row
    state._campaign_diagnostics = diagnostics
    ledger = deepcopy(planner.ledger)
    visit = service_visit(planner, first)
    assert visit.steps == first.steps
    assert visit.id == first.id
    assert planner.ledger == ledger
    if diagnostics:
        assert visit.materials['service_visit']['rejections'] == {'other_cell_emergency': 1}
    else:
        assert visit == first


@pytest.mark.parametrize('role,name', [
    ('solid:1:2:coal:fuel:send', 'inserter'),
    ('solid:1:2:iron-plate:input:receive', 'inserter'),
    ('solid:1:2:coal:fuel:belt:1', 'transport-belt'),
    ('utility:pumpjack', 'pumpjack'),
    ('utility:landing-pad', 'cargo-landing-pad'),
    ('stock:123', 'wooden-chest'),
    ('stock:124', 'iron-chest'),
    ('stock:125', 'steel-chest'),
    ('bootstrap-output:iron-ore', 'wooden-chest'),
    ('buffer:advanced-oil-processing:heavy-oil', 'storage-tank'),
])
def test_native_registered_support_roles_and_mismatched_prototypes(role, name):
    state, planner, first, optional, cell = fixture('lab')
    entity = machine(name)
    state.factory['entities'][role] = entity
    assert ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert len(service_visit(planner, first).steps) > 1
    entity['name'] = 'stone-furnace'
    entity['crafting'] = False
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('activity', [None, 0, 1, 'missing'])
def test_burner_requires_boolean_crafting_evidence(activity):
    state, planner, first, optional, cell = fixture('lab')
    entity = machine('stone-furnace', fuel={})
    if activity == 'missing':
        entity.pop('crafting', None)
    else:
        entity['crafting'] = activity
    state.factory['entities']['other:furnace'] = entity
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('role', ['', '   ', '\t'])
def test_blank_outside_role_cannot_authorize_grouping(role):
    state, planner, first, optional, cell = fixture('lab')
    state.factory['entities'][role] = machine('stone-furnace', crafting=False)
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('resource', ['iron-ore', 'copper-ore'])
@pytest.mark.parametrize('kind', ['lab', 'output'])
def test_outpost_grouping_requires_matching_parts_and_drill_fuel(resource, kind):
    state, planner, first, optional, cell = fixture(kind)
    chest = machine('wooden-chest')
    drill = machine('burner-mining-drill', crafting=False, fuel={'coal': 2})
    state.factory['entities'].update({
        f'outpost:{resource}:chest': chest,
        f'outpost:{resource}:drill': drill,
    })
    assert ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert len(service_visit(planner, first).steps) > 1

    for fuel in ({}, {'coal': 1}, {'coal': '2'}):
        drill['fuel'] = fuel
        assert service_visit(planner, first) == first
    drill['fuel'] = {'coal': 2}
    for part in (chest, drill):
        original = part['name']
        part.update(name='stone-furnace', crafting=False)
        assert service_visit(planner, first) == first
        part['name'] = original


@pytest.mark.parametrize('role', [
    'outpost:coal:drill', 'outpost:iron-ore:arm',
    'buffer::water', 'buffer:recipe:', 'buffer:recipe:water:extra',
])
def test_invalid_native_role_cannot_fall_back_to_catalog(role):
    state, planner, first, _, _ = fixture('lab')
    state.factory['entities'][role] = machine('stone-furnace', crafting=False)
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('kind', ['lab', 'output'])
def test_boiler_with_wrong_role_cannot_bypass_fuel_check(kind):
    state, planner, first, optional, cell = fixture(kind)
    planner.catalog.machines['boiler'] = {'burner': True}
    state.factory['entities']['other:boiler'] = machine('boiler', crafting=False, fuel={})
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('role,name', [
    (f'input:{2**53}:drill', 'burner-mining-drill'),
    (f'input:{2**53}:belt:1', 'transport-belt'),
    (f'output-arm:{2**53}', 'burner-inserter'),
    (f'output-chest:{2**53}', 'wooden-chest'),
    (f'stock:{2**53}', 'wooden-chest'),
    ('input:0:drill', 'burner-mining-drill'),
    ('input:0:belt:1', 'transport-belt'),
    ('input:123:belt:0', 'transport-belt'),
    ('input:123:belt:65', 'transport-belt'),
    *[(f'coal:{consumer}:{part}', name)
      for consumer in ('coal:bad', 'x' * 49, 'bad\trole', 'café')
      for part, name in [('chest', 'wooden-chest'), ('drill', 'electric-mining-drill'),
                         ('send', 'inserter'), ('receive', 'inserter'), ('belt:1', 'transport-belt')]],
    *[(f'solid:{route}:{part}', name)
      for route in ('1:1:coal:fuel', '1:2:iron-plate:fuel', f'{2**53}:2:coal:fuel',
                    f'1:{2**53}:coal:fuel', '1:2:café:input', '1:2:' + 'x' * 65 + ':input')
      for part, name in [('send', 'inserter'), ('receive', 'inserter'), ('belt:1', 'transport-belt')]],
    ('solid:0:2:coal:fuel:send', 'inserter'),
    ('solid:1:0:coal:fuel:belt:1', 'transport-belt'),
    ('solid:1:2:coal:fuel:belt:0', 'transport-belt'),
    ('solid:1:2:coal:fuel:belt:25', 'transport-belt'),
    ('coal:recipe:iron-plate:belt:0', 'transport-belt'),
    ('coal:recipe:iron-plate:belt:25', 'transport-belt'),
    ('output-chest:0', 'wooden-chest'),
    ('stock:0', 'wooden-chest'),
])
def test_invalid_route_component_identity_blocks_grouping(role, name):
    state, planner, first, optional, cell = fixture('lab')
    state.factory['entities'][role] = machine(name, fuel={'coal': 2})
    assert not ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('kind', ['lab', 'output'])
@pytest.mark.parametrize('name', ['small-electric-pole', 'medium-electric-pole', 'big-electric-pole', 'substation'])
def test_registered_pole_and_route_allow_grouping(kind, name):
    state, planner, first, optional, cell = fixture(kind)
    pole = machine(name, unit_number=1234)
    state.factory['entities'].update({
        'power:route': pole,
        'solid:1:2:coal:fuel:send': machine('inserter'),
        'solid:1:2:coal:fuel:belt:24': machine('transport-belt'),
        'coal:recipe:iron-plate:drill': machine('electric-mining-drill'),
    })
    assert ServiceBudget(planner, first.steps[0], cell).admit(optional)
    assert len(service_visit(planner, first).steps) > 1
    for unit in (None, 0, True, '1234', 2**53):
        pole['unit_number'] = unit
        assert service_visit(planner, first) == first
    pole['unit_number'] = 1234
    pole['name'] = 'unknown-electric-pole'
    assert service_visit(planner, first) == first


@pytest.mark.parametrize('role', [
    'input:123:belt:64', 'solid:1:2:coal:fuel:belt:24', 'coal:recipe:iron-plate:belt:24',
    'coal:' + 'x' * 48 + ':belt:24',
    f'solid:1:{2**53 - 1}:' + 'x' * 64 + ':input:belt:24',
])
def test_route_belt_upper_bound_allows_grouping(role):
    state, planner, first, optional, cell = fixture('lab')
    state.factory['entities'][role] = machine('transport-belt')
    assert ServiceBudget(planner, first.steps[0], cell).admit(optional)
