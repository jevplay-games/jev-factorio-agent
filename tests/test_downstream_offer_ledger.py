"""Decision-local ledger reuse against the original uncached capture pattern."""
from copy import deepcopy
from dataclasses import replace


from jev_factorio.planning import solid_investment as policy
from solid_routes_fixtures import build, row
from test_solid_investment import scenario, service_history


def multiple_routes(monkeypatch, state):
    """Exercise the real valuation and ledger with two independently ordered offers."""
    original = deepcopy(row(state))
    routes = {key: {**deepcopy(original), 'route': key} for key in ('a-route', 'b-route')}
    builder = policy.build_candidates(state, 'rocket_launch')[0]
    builders = []
    for key in routes:
        step = builder.steps[0]
        builders.append(replace(builder, id=builder.id + key,
                                steps=(replace(step, parameters={**step.parameters, 'route': key}),)))
    monkeypatch.setattr(policy.contract, 'routes', lambda snapshot: routes)
    monkeypatch.setattr(policy.contract, 'current', lambda route, snapshot: True)
    monkeypatch.setattr(policy, 'build_candidates', lambda snapshot, goal: builders)
    return routes


def evaluate(monkeypatch, state, data, history, *, uncached=False, **kwargs):
    captures = []
    capture = policy.SupplyLedger.capture
    def counted(*args, **options):
        captures.append(1)
        return capture(*args, **options)
    with monkeypatch.context() as patch:
        patch.setattr(policy.SupplyLedger, 'capture', counted)
        if uncached:
            patch.setattr(policy, '_ledger_supplier',
                          lambda snapshot, catalog, *, reserved=None, job=None:
                          lambda: policy.SupplyLedger.capture(snapshot, catalog, reserved=reserved, job=job))
        result = policy.candidates(state, data, 'rocket_launch', outcomes=history, **kwargs)
    return result, len(captures)


def test_multiple_fully_stocked_routes_match_uncached_baseline(monkeypatch):
    state, data = scenario(); history = service_history(state)
    multiple_routes(monkeypatch, state)
    baseline, old_count = evaluate(monkeypatch, state, data, history, uncached=True)
    actual, count = evaluate(monkeypatch, state, data, history)
    assert actual == baseline
    plans, diagnostics = actual
    assert [p.steps[0].parameters['route'] for p in plans] == ['a-route', 'b-route']
    assert all(diagnostics['routes'][key]['eligible'] for key in ('a-route', 'b-route'))
    assert all(diagnostics['routes'][key]['manual_game_ticks_estimate'] > 0 for key in ('a-route', 'b-route'))
    assert (old_count, count) == (3, 1)


def test_unavailable_research_does_not_capture(monkeypatch):
    state, data = scenario(); history = service_history(state)
    multiple_routes(monkeypatch, state)
    state.factory['research_progress'] = 1
    baseline, old_count = evaluate(monkeypatch, state, data, history, uncached=True)
    actual, count = evaluate(monkeypatch, state, data, history)
    assert actual == baseline
    assert actual[1]['reason'] == 'current_research_unknown_or_complete'
    assert (old_count, count) == (0, 0)


def test_paid_project_preserves_ownership_when_research_unavailable(monkeypatch):
    state, data = scenario(); history = service_history(state)
    build(state)
    routes = multiple_routes(monkeypatch, state)
    routes['b-route']['state'] = 'proposed'
    state.factory['research_progress'] = 1
    baseline, old_count = evaluate(monkeypatch, state, data, history, uncached=True)
    actual, count = evaluate(monkeypatch, state, data, history)
    assert actual == baseline
    assert actual[1]['routes']['a-route']['reason'] == 'preserve_paid_commitment'
    assert actual[1]['routes']['b-route']['reason'] == 'existing_paid_project'
    assert (old_count, count) == (1, 1)


def test_capture_failure_keeps_existing_diagnostics_and_retries(monkeypatch):
    state, data = scenario(); history = service_history(state)
    routes = multiple_routes(monkeypatch, state)
    routes['a-route']['state'] = 'building'
    baseline, old_count = evaluate(monkeypatch, state, data, history, uncached=True, reserved={'inserter': 99})
    actual, count = evaluate(monkeypatch, state, data, history, reserved={'inserter': 99})
    assert actual == baseline
    assert actual[1]['reason'] == 'bounded_demand_unavailable'
    assert actual[1]['routes']['a-route']['reason'] == 'reservation_or_supply_invalid'
    assert (old_count, count) == (2, 2)


def test_next_decision_uses_changed_reservations(monkeypatch):
    state, data = scenario(); history = service_history(state)
    multiple_routes(monkeypatch, state)
    first, count = evaluate(monkeypatch, state, data, history)
    assert len(first[0]) == 2 and count == 1
    baseline, _ = evaluate(monkeypatch, state, data, history, uncached=True, reserved={'inserter': 1},
                           failures={})
    second, _ = evaluate(monkeypatch, state, data, history, reserved={'inserter': 1}, failures={})
    assert second == baseline
    assert second != first


def test_early_exit_and_public_requirements(monkeypatch):
    state, data = scenario(); history = service_history(state)
    captures = []
    capture = policy.SupplyLedger.capture
    def counted(*args, **kwargs):
        captures.append(1)
        return capture(*args, **kwargs)
    monkeypatch.setattr(policy.SupplyLedger, 'capture', counted)
    assert policy.candidates(state, data, 'other', outcomes=history)[0] == []
    assert not captures
    assert policy.requirements(state, data)[1] == 'current_research_recipe_bill'
    assert len(captures) == 1


def test_acquisition_and_fresh_dispatch_capture_independently(monkeypatch):
    state, data = scenario(); history = service_history(state)
    state.inventory.update({'inserter': 0, 'transport-belt': 0, 'iron-plate': 200, 'copper-plate': 100})
    state.player_position = {'x': 0, 'y': 0}
    captures = []
    capture = policy.SupplyLedger.capture
    def counted(*args, **kwargs):
        captures.append(1)
        return capture(*args, **kwargs)
    monkeypatch.setattr(policy.SupplyLedger, 'capture', counted)
    plans, _ = policy.candidates(state, data, 'rocket_launch', outcomes=history)
    assert plans and plans[0].materials[policy.MARKER]['stage'] == 'kit'
    assert len(captures) == 2  # decision ledger and separate funding evidence
    assert policy.fresh_permission(plans[0], plans[0].steps[0], state, data, outcomes=history)
    assert len(captures) == 4  # fresh research and fresh funding evidence
