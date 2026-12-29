"""A fresh science observation refreshes the composed decision frontier."""
from copy import deepcopy

from jev_factorio.planning.decision_support import scheduling_context
from test_factory import recipe
from test_input_route_integration import RouteLoop, controller
from test_maintenance_progress import progress_scenario


PACK = 'logistic-science-pack'


def is_delivery(plan):
    step = plan.steps[0]
    return (step.action == 'factory_insert'
            and step.parameters.get('role') == 'utility:lab'
            and step.parameters.get('item') == PACK)


def assert_required_fuel(plans):
    fuel = next(p for p in plans if p.steps[0].action == 'factory_insert'
                and p.steps[0].parameters.get('role') == 'input:drill'
                and p.steps[0].parameters.get('item') == 'coal')
    assert fuel.materials['fuel_service']['consumers'][0]['role'] == 'input:drill'
    assert fuel.materials['local_objective']['item'] == PACK
    assert fuel.materials['batches']['iron-plate'] > 0
    assert fuel.materials['batches']['transport-belt'] > 0


def test_fresh_science_delivery_after_fuel_frontier_and_removal(tmp_path):
    backend, data = progress_scenario(fuel=1, coal=50, science=0)
    backend.state.factory['entities']['out:chest']['output'].clear()
    # This synthetic science chain requires iron plates from the serviced route.
    backend.state.inventory['transport-belt'] = 0
    data.recipes['transport-belt'] = recipe('transport-belt', {'iron-plate': 1})
    loop = controller(backend, tmp_path, kind=RouteLoop)
    calls = []
    observe = backend.observe

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError('candidate compilation must not call the backend')

    backend.execute = forbidden
    backend.act = forbidden

    initial = observe()
    initial_view = deepcopy(initial.for_jev())
    assert initial.inventory.get('coal', 0) == 50
    assert initial.inventory.get(PACK, 0) == 0
    assert initial.factory['entities']['input:drill']['fuel']['coal'] == 1
    assert initial.factory['entities']['out:chest']['output'] == {}
    state_before_compile = deepcopy(backend.state)
    backend.observe = forbidden
    initial_plans, _ = loop._compile_candidates(initial)
    assert not any(is_delivery(p) for p in initial_plans)
    assert_required_fuel(initial_plans)
    assert initial.for_jev() == initial_view
    assert backend.state == state_before_compile
    assert calls == []

    backend.state.inventory[PACK] = 20
    backend.observe = observe
    with_packs = observe()
    science_view = deepcopy(with_packs.for_jev())
    state_before_compile = deepcopy(backend.state)
    backend.observe = forbidden
    science_plans, _ = loop._compile_candidates(with_packs)
    delivery = next(p for p in science_plans if is_delivery(p))
    context = scheduling_context(with_packs, loop.catalog, science_plans, 'rocket_launch')
    assert context['deterministic_ranking'][0] == delivery.id
    assert 'due_research_delivery:' + PACK in context['candidate_evidence'][delivery.id]['reasons']
    assert with_packs.for_jev() == science_view
    assert backend.state == state_before_compile
    assert calls == []

    backend.state.inventory[PACK] = 0
    backend.observe = observe
    without_packs = observe()
    later_view = deepcopy(without_packs.for_jev())
    state_before_compile = deepcopy(backend.state)
    backend.observe = forbidden
    later_plans, _ = loop._compile_candidates(without_packs)
    assert not any(is_delivery(p) for p in later_plans)
    assert_required_fuel(later_plans)
    assert without_packs.for_jev() == later_view
    assert backend.state == state_before_compile
    assert calls == []
