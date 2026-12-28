from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio.planning.decision_support import add_current_raw_bill_evidence
from jev_factorio.planning.demand import SupplyLedger
from test_current_raw_bill_evidence import case, _enable_supported_launch_payload


def multi_case():
    state, data, plans, rows, gather = case()
    other = replace(gather, id='other-target')
    rows[other.id] = deepcopy(rows[gather.id])
    rows[other.id]['local_target']['item'] = 'copper-cable'
    rows[other.id]['local_target']['inventory_target'] = 30
    rows[other.id]['raw_prerequisite']['planner_item_path'] = [
        'copper-cable', 'copper-plate', 'copper-ore']
    invalid = replace(gather, id='invalid')
    rows[invalid.id] = deepcopy(rows[gather.id])
    rows[invalid.id]['gather_start_evidence']['session_id'] = 'stale'
    return state, data, [gather, other, invalid], rows


def instrument_capture(monkeypatch, failure=False):
    original = SupplyLedger.capture
    calls = []

    def capture(cls, *args, **kwargs):
        calls.append(1)
        if failure:
            raise ValueError('unsupported supply')
        return original(*args, **kwargs)

    monkeypatch.setattr(SupplyLedger, 'capture', classmethod(capture))
    return calls


def independent(state, data, plans, rows):
    expected = deepcopy(rows)
    for plan in plans:
        add_current_raw_bill_evidence(state, data, [plan], expected)
    return expected


def test_batch_matches_independent_rows_and_reversed_order(monkeypatch):
    state, data, plans, rows = multi_case()
    expected = independent(state, data, plans, rows)
    assert all('current_raw_material_bill' in expected[p.id] for p in plans[:2])
    assert 'current_raw_material_bill' not in expected[plans[2].id]
    calls = instrument_capture(monkeypatch)
    original = deepcopy((state, plans, rows))
    for order in (plans, list(reversed(plans))):
        actual = deepcopy(rows)
        add_current_raw_bill_evidence(state, data, order, actual)
        assert actual == expected
    assert len(calls) == 2
    assert (state, plans, rows) == original


def test_no_capture_for_disqualified_candidates(monkeypatch):
    state, data, plans, rows = multi_case()
    for row in rows.values():
        row['unknowns'] = ['missing']
    before = deepcopy(rows)
    calls = instrument_capture(monkeypatch)
    add_current_raw_bill_evidence(state, data, plans, rows)
    assert rows == before
    assert not calls


def test_failed_common_capture_suppresses_all_proofs(monkeypatch):
    state, data, plans, rows = multi_case()
    before = deepcopy(rows)
    calls = instrument_capture(monkeypatch, failure=True)
    add_current_raw_bill_evidence(state, data, plans, rows)
    assert rows == before
    assert len(calls) == 1


@pytest.mark.parametrize('change', ['inventory', 'reservation', 'queued'])
def test_fresh_capture_after_observation_changes(monkeypatch, change):
    state, data, plans, rows = multi_case()
    calls = instrument_capture(monkeypatch)
    first = deepcopy(rows)
    add_current_raw_bill_evidence(state, data, plans, first)
    assert 'current_raw_material_bill' in first[plans[0].id]
    if change == 'inventory':
        state.inventory['iron-ore'] += 1
    elif change == 'reservation':
        state.inventory['raw-fish'] = 1
        _enable_supported_launch_payload(state, data)
    else:
        state.factory['entities']['recipe:iron-plate'].update(
            recipe='iron-plate', input={'iron-ore': 1})
    second = deepcopy(rows)
    add_current_raw_bill_evidence(state, data, plans, second)
    assert len(calls) == 2
    if change == 'inventory':
        assert second[plans[0].id]['current_raw_material_bill'] != first[plans[0].id]['current_raw_material_bill']
    else:
        assert all('current_raw_material_bill' not in row for row in second.values())


def test_material_solver_cannot_mutate_shared_inputs(monkeypatch):
    state, data, plans, rows = multi_case()
    expected = independent(state, data, plans, rows)
    original = type(data).material_plan

    def destructive(self, item, target, stock, researched):
        result = original(self, item, target, stock, researched)
        stock.clear()
        researched.clear()
        return result

    monkeypatch.setattr(type(data), 'material_plan', destructive)
    add_current_raw_bill_evidence(state, data, plans, rows)
    assert rows == expected


def test_one_target_solver_failure_does_not_suppress_other_target(monkeypatch):
    state, data, plans, rows = multi_case()
    expected = independent(state, data, plans, rows)
    original = type(data).material_plan

    def selective_failure(self, item, target, stock, researched):
        if item == 'lab':
            stock.clear()
            raise ValueError('unsupported target')
        return original(self, item, target, stock, researched)

    monkeypatch.setattr(type(data), 'material_plan', selective_failure)
    add_current_raw_bill_evidence(state, data, plans, rows)
    assert 'current_raw_material_bill' not in rows[plans[0].id]
    assert rows[plans[1].id] == expected[plans[1].id]
    assert rows[plans[2].id] == expected[plans[2].id]
