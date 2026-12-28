from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio.planning import decision_support
from test_mining_outposts import native_direct_parent_demand_plans


@pytest.mark.parametrize('where,field', [
    ('parent_request', 'schema'),
    ('marked_request', 'schema'),
    ('purpose_request', 'schema'),
    ('parent_request', 'observed_tick'),
    ('parent_request', 'requested_amount'),
    ('marked_request', 'observed_tick'),
    ('marked_request', 'requested_amount'),
    ('purpose_request', 'observed_tick'),
    ('purpose_request', 'requested_amount'),
    ('purpose', 'observed_tick'),
    ('parent_intent', 'observed_tick'),
    ('purpose_intent', 'observed_tick'),
    ('parent_local', 'inventory_target'),
    ('direct_local', 'inventory_target'),
    ('purpose_local', 'inventory_target'),
    ('compiled', 'quantity'),
    ('compiled', 'inventory_target'),
    ('compiled', 'ready_work_raw_target'),
])
def test_equal_numeric_substitution_in_one_copy_is_not_current_purpose(where, field):
    state, data, _, plans = native_direct_parent_demand_plans()
    parent, direct = plans
    parent_materials, direct_materials = deepcopy(parent.materials), deepcopy(direct.materials)
    marker = direct_materials['direct_alternative_to_proposed_outpost']
    purpose = marker['parent_purpose']
    copies = {
        'parent_request': parent_materials['proposed_outpost_request'],
        'marked_request': marker['proposed_outpost_request'],
        'purpose_request': purpose['proposed_outpost_request'],
        'purpose': purpose,
        'parent_intent': parent_materials['work_intent'],
        'purpose_intent': purpose['work_intent'],
        'parent_local': parent_materials['local_objective'],
        'direct_local': direct_materials['local_objective'],
        'purpose_local': purpose['local_objective'],
        'compiled': marker['compiled_gather_target'],
    }
    copies[where][field] = (True if field == 'schema'
                            else float(copies[where][field]))
    pair = [replace(parent, materials=parent_materials),
            replace(direct, materials=direct_materials)]
    before = repr(pair)
    row = decision_support.candidate_evidence(state, data, pair)[direct.id]
    assert row['direct_alternative_parent_demand_start_evidence'] is None
    assert row['work_scope_provenance']['basis'] == 'current_parent_demand_not_verified'
    assert repr(pair) == before


@pytest.mark.parametrize('where,annotation,field', [
    ('purpose', 'utility_power_prerequisite', 'consumer_unit'),
    ('purpose', 'utility_power_prerequisite', 'observed_tick'),
    ('purpose', 'economics', 'observed_tick'),
    ('parent', 'economics', 'observed_tick'),
])
def test_float_in_one_late_annotation_withholds_witness(where, annotation, field):
    state, data, _, plans = native_direct_parent_demand_plans(late_annotations=True)
    parent, direct = plans
    parent_materials = deepcopy(parent.materials)
    direct_materials = deepcopy(direct.materials)
    marker = direct_materials['direct_alternative_to_proposed_outpost']
    source = parent_materials if where == 'parent' else marker['parent_purpose']
    source[annotation][field] = float(source[annotation][field])
    pair = [replace(parent, materials=parent_materials),
            replace(direct, materials=direct_materials)]
    before = repr(pair)
    row = decision_support.candidate_evidence(state, data, pair)[direct.id]
    assert row['direct_alternative_parent_demand_start_evidence'] is None
    assert row['work_scope_provenance']['basis'] == 'current_parent_demand_not_verified'
    assert repr(pair) == before


@pytest.fixture
def recurring_production_pair():
    state, data, _, plans = native_direct_parent_demand_plans()
    parent, direct = plans
    economics = {
        'basis': 'catalog-and-policy-estimate',
        'objective': 'recurring_machine_production',
        'item': 'pipe',
        'machine': 'assembling-machine-1',
        'investment_ticks': 600,
        'workload': 40,
    }
    parent.materials['economics'] = economics
    marker = direct.materials['direct_alternative_to_proposed_outpost']
    marker['parent_purpose']['economics'] = economics.copy()
    return state, data, plans


@pytest.mark.parametrize('where', ['parent', 'purpose'])
@pytest.mark.parametrize('field', ['investment_ticks', 'workload'])
def test_float_in_recurring_count_withholds_witness(recurring_production_pair, where, field):
    state, data, plans = recurring_production_pair
    parent, direct = plans
    marker = direct.materials['direct_alternative_to_proposed_outpost']
    source = parent.materials if where == 'parent' else marker['parent_purpose']
    economics = source['economics']
    economics[field] = float(economics[field])
    row = decision_support.candidate_evidence(state, data, plans)[direct.id]
    assert row['direct_alternative_parent_demand_start_evidence'] is None
    assert row['work_scope'] != 'immediate'
    assert row['work_scope_provenance']['basis'] == 'current_parent_demand_not_verified'


@pytest.mark.parametrize('fractional_estimate', [False, True])
def test_economics_without_observed_tick_remains_immediate(recurring_production_pair, fractional_estimate):
    state, data, plans = recurring_production_pair
    parent, direct = plans
    if fractional_estimate:
        marker = direct.materials['direct_alternative_to_proposed_outpost']
        for source in (parent.materials, marker['parent_purpose']):
            source['economics'].update(objective='supplied_production_bottleneck',
                                       estimated_saved_ticks=1850.5)
    row = decision_support.candidate_evidence(state, data, plans)[direct.id]
    assert row['direct_alternative_parent_demand_start_evidence'] is not None
    assert row['work_scope'] == 'immediate'


@pytest.mark.parametrize('field', ['resource_inventory_now', 'target_inventory_after_this_step', 'observed_tick'])
def test_invalid_gather_start_copy_withholds_witness(monkeypatch, field):
    state, data, _, plans = native_direct_parent_demand_plans()
    before = repr(plans)
    original = decision_support._direct_alternative_parent_demand_start_evidence

    def alter_start(snapshot, catalog, candidates, plan, raw, start):
        if isinstance(start, dict):
            start = dict(start)
            start[field] = False if field == 'resource_inventory_now' else float(start[field])
        return original(snapshot, catalog, candidates, plan, raw, start)

    monkeypatch.setattr(decision_support, '_direct_alternative_parent_demand_start_evidence', alter_start)
    row = decision_support.candidate_evidence(state, data, plans)[plans[1].id]
    assert row['direct_alternative_parent_demand_start_evidence'] is None
    assert row['work_scope_provenance']['basis'] == 'current_parent_demand_not_verified'
    assert repr(plans) == before


def test_negative_parent_target_inventory_withholds_witness():
    state, data, _, plans = native_direct_parent_demand_plans()
    state.inventory['pipe'] = -1
    before = repr(plans)
    row = decision_support.candidate_evidence(state, data, plans)[plans[1].id]
    assert row['direct_alternative_parent_demand_start_evidence'] is None
    assert row['work_scope_provenance']['basis'] == 'current_parent_demand_not_verified'
    assert repr(plans) == before


@pytest.mark.parametrize('late', [False, True])
def test_valid_pair_remains_immediate(late):
    state, data, _, plans = native_direct_parent_demand_plans(late_annotations=late)
    before = repr(plans)
    row = decision_support.candidate_evidence(state, data, plans)[plans[1].id]
    evidence = row['direct_alternative_parent_demand_start_evidence']
    assert evidence is not None
    assert evidence['parent_proposed_request_amount'] == 20
    assert evidence['gather_quantity'] == 41
    assert repr(plans) == before


@pytest.mark.parametrize('absent', [True, False])
def test_absent_optional_horizon_remains_valid(monkeypatch, absent):
    state, data, _, plans = native_direct_parent_demand_plans()
    parent, direct = plans
    parent_materials, direct_materials = deepcopy(parent.materials), deepcopy(direct.materials)
    marker = direct_materials['direct_alternative_to_proposed_outpost']
    parent_materials['proposed_outpost_request']['requested_amount'] = 41
    marker['requested_amount'] = 41
    marker['proposed_outpost_request']['requested_amount'] = 41
    marker['parent_purpose']['proposed_outpost_request']['requested_amount'] = 41
    if absent:
        marker['compiled_gather_target'].pop('ready_work_raw_target', None)
    else:
        marker['compiled_gather_target']['ready_work_raw_target'] = None
    pair = [replace(parent, materials=parent_materials), replace(direct, materials=direct_materials)]
    before = repr(pair)
    monkeypatch.setattr(decision_support, '_ready_work_raw_target', lambda *args: (True, None))
    row = decision_support.candidate_evidence(state, data, pair)[direct.id]
    assert row['direct_alternative_parent_demand_start_evidence']['ready_work_raw_target'] is None
    assert repr(pair) == before
