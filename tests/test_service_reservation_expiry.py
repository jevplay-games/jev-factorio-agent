from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from jev_factorio.planning.decision_support import (
    _paid_service_input_start_evidence,
    _paid_service_output_start_evidence,
)
from jev_factorio.planning.factory import FactoryPlanner
from jev_factorio.planning.service_visits import service_visit
from test_paid_service_input_start import setup as input_case
from test_paid_service_output_start import case as output_case


def make_case(kind):
    if kind == 'input':
        catalog, snapshot, plan, _, _, _ = input_case()
        evidence = _paid_service_input_start_evidence
    else:
        snapshot, catalog, plan = output_case()
        evidence = _paid_service_output_start_evidence
    first = plan.steps[0]
    atomic = replace(plan, id=f"factory:{first.action}:{first.parameters['role']}",
                     steps=(first,), materials={k: v for k, v in plan.materials.items()
                                                if k != 'service_visit'})
    planner = FactoryPlanner(catalog, snapshot, plan.goal)
    planner.targets = {}
    planner.ledger = SimpleNamespace(carried=dict(snapshot.inventory))
    return catalog, snapshot, plan, atomic, planner, evidence


@pytest.mark.parametrize('kind', ['input', 'output'])
def test_reserved_tail_withdraws_old_evidence_and_release_readmits(kind):
    catalog, snapshot, old, atomic, planner, evidence = make_case(kind)
    assert evidence(snapshot, catalog, old)
    unrelated = {'identity': (snapshot.session_id, snapshot.tick),
                 'marker': {'first_role': 'unrelated'}}
    snapshot._paid_service_admissions['unrelated'] = deepcopy(unrelated)
    before_factory = deepcopy(snapshot.factory)
    before_inventory = deepcopy(snapshot.inventory)
    planner.ledger.carried['coal'] = 0
    single = service_visit(planner, atomic)
    assert single.steps == (old.steps[0],)
    assert old.id not in snapshot._paid_service_admissions
    assert snapshot._paid_service_admissions['unrelated'] == unrelated
    assert evidence(snapshot, catalog, old) is None
    assert snapshot.factory == before_factory and snapshot.inventory == before_inventory
    planner.ledger.carried['coal'] = snapshot.inventory['coal']
    fresh = service_visit(planner, atomic)
    assert fresh.steps == old.steps
    assert evidence(snapshot, catalog, fresh)
    assert snapshot._paid_service_admissions['unrelated'] == unrelated


def test_unfunded_first_transfer_also_withdraws_old_admission():
    catalog, snapshot, old, atomic, planner, evidence = make_case('input')
    assert evidence(snapshot, catalog, old)
    planner.ledger.carried['copper-ore'] = 0
    assert service_visit(planner, atomic) == atomic
    assert old.id not in snapshot._paid_service_admissions
    assert evidence(snapshot, catalog, old) is None


@pytest.mark.parametrize('kind', ['input', 'output'])
def test_valid_admission_survives_single_step_budget_and_repeated_qualification(kind):
    catalog, snapshot, old, atomic, planner, evidence = make_case(kind)
    assert evidence(snapshot, catalog, old)
    assert len(service_visit(planner, atomic, max_steps=1).steps) == 1
    assert evidence(snapshot, catalog, old)
    assert evidence(snapshot, catalog, old)
    assert service_visit(planner, atomic).steps == old.steps
    assert evidence(snapshot, catalog, old)


@pytest.mark.parametrize('kind', ['input', 'output'])
def test_reduced_surplus_does_not_expire_an_affordable_visit(kind):
    catalog, snapshot, _, atomic, planner, evidence = make_case(kind)
    snapshot.inventory['coal'] += 10
    planner.ledger.carried['coal'] = snapshot.inventory['coal']
    visit = service_visit(planner, atomic)
    cost = visit.steps[1].costs['coal']
    assert evidence(snapshot, catalog, visit)
    planner.ledger.carried['coal'] = cost
    assert len(service_visit(planner, atomic, max_steps=1).steps) == 1
    assert evidence(snapshot, catalog, visit)
