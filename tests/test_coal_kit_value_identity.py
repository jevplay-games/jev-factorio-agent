"""Coal offer identity remains type faithful through plan serialization."""
from copy import deepcopy
from dataclasses import asdict
import json

import pytest

from jev_factorio.planning import coal_funding as funding
from jev_factorio.skills import Plan
from test_coal_kit_funding import Backend


@pytest.fixture(params=['output', 'craft'])
def offer(request):
    backend = Backend(request.param)
    snapshot = backend.state
    plan, _ = funding.candidate(snapshot, backend.data)
    assert plan.steps[0].action == ('factory_extract' if request.param == 'output' else 'factory_craft')
    snapshot._coal_kit_annotations = {plan.id: deepcopy(plan.to_dict())}
    return backend, snapshot, plan


def reloaded(plan):
    return Plan.from_dict(json.loads(json.dumps(plan.to_dict())))


def test_normal_offer_survives_reload_and_tick_advance(offer):
    backend, snapshot, plan = offer
    plan = reloaded(plan)
    assert funding.ranking_marker(plan, snapshot)
    snapshot._coal_kit_annotations = json.loads(json.dumps(snapshot._coal_kit_annotations))
    assert funding.ranking_marker(plan, snapshot)
    state = funding.start(plan, snapshot, backend.data)
    backend.advance()
    assert funding.fresh_permission(plan, plan.steps[0], snapshot, backend.data, state=state, reserved=state['held'])
    if plan.steps[0].action == 'factory_extract':
        receipt = plan.steps[0].parameters['receipt']
        snapshot.factory['receipts'][receipt] = {}
        assert not funding.fresh_permission(plan, plan.steps[0], snapshot, backend.data, state=state, reserved=state['held'])
    assert not backend.calls


def test_boolean_schema_does_not_match_integer_marker(offer):
    backend, snapshot, plan = offer
    plan = reloaded(plan)
    plan.materials[funding.MARKER]['schema'] = True
    assert not funding.ranking_marker(plan, snapshot)
    assert not funding.fresh_permission(plan, plan.steps[0], snapshot, backend.data)
    assert not backend.calls


def test_extract_receipt_must_remain_bound_to_original_tick():
    backend = Backend('output')
    snapshot = backend.state
    plan, _ = funding.candidate(snapshot, backend.data)
    backend.advance()
    assert funding.fresh_permission(plan, plan.steps[0], snapshot, backend.data)
    plan.steps[0].parameters['receipt'] = plan.steps[0].parameters['receipt'].replace('300:', '301:', 1)
    assert not funding.fresh_permission(plan, plan.steps[0], snapshot, backend.data)
    assert not backend.calls


@pytest.mark.parametrize('path', [
    ('materials', 'coal_kit', 'schema'),
    ('materials', 'coal_kit', 'observed_tick'),
    ('materials', 'coal_kit_cost', 'acquisition_actions_estimate'),
    ('materials', 'coal_kit_cost', 'native_flow_proven'),
    ('materials', 'coal_kit_cost', 'kit_components', 'wooden-chest'),
    ('steps', 0, 'threshold'),
    ('steps', 0, 'timeout_ticks'),
])
def test_equal_but_differently_typed_offer_loses_permissions(offer, path):
    backend, snapshot, original = offer
    plan = reloaded(original)
    data = plan.to_dict()
    target = data
    for part in path[:-1]:
        target = target[part]
    value = target[path[-1]]
    target[path[-1]] = int(value) if isinstance(value, bool) else float(value)
    # Mutate after construction so the identity boundary is tested even for
    # fields independently validated by Step's constructor.
    if path[0] == 'steps':
        object.__setattr__(plan.steps[0], path[-1], target[path[-1]])
    else:
        dest = plan.materials
        for part in path[1:-1]:
            dest = dest[part]
        dest[path[-1]] = target[path[-1]]
    assert not funding.ranking_marker(plan, snapshot)
    assert not funding.fresh_permission(plan, plan.steps[0], snapshot, backend.data)
    assert not backend.calls


def test_step_costs_and_parameters_are_type_faithful(offer):
    backend, snapshot, original = offer
    for field in ('parameters', 'costs'):
        plan = reloaded(original)
        values = getattr(plan.steps[0], field)
        if not values:
            continue
        key = next((k for k, v in values.items() if type(v) is int), None)
        assert key is not None
        values[key] = float(values[key])
        assert not funding.ranking_marker(plan, snapshot)
        assert not funding.fresh_permission(plan, plan.steps[0], snapshot, backend.data)
    assert not backend.calls


def test_supplied_step_must_match_selected_step_with_type_fidelity(offer):
    backend, snapshot, plan = offer
    other = deepcopy(plan.steps[0])
    object.__setattr__(other, 'threshold', float(other.threshold))
    assert asdict(other) == asdict(plan.steps[0])
    assert not funding.fresh_permission(plan, other, snapshot, backend.data)
    assert not backend.calls
