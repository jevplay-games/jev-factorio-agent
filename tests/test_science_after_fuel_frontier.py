"""A fresh science observation refreshes the composed decision frontier."""
from copy import deepcopy

from jev_factorio.planning.decision_support import scheduling_context
from jev_factorio.planning.input_routes import InputRoutePlanner
from test_input_route_integration import RouteLoop, controller
from test_maintenance_progress import progress_scenario


PACK = 'logistic-science-pack'


def test_fresh_science_delivery_after_fuel_frontier_and_removal(tmp_path):
    backend, _ = progress_scenario(fuel=1, coal=50, science=0)
    backend.state.factory['entities']['out:chest']['output'].clear()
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
    loop._compile_candidates(initial)
    # The composed production frontier has no lab delivery without stock. The
    # currently required input route still exposes its bounded coal service.
    fuel = InputRoutePlanner(loop.catalog, initial, 'rocket_launch')._need('iron-plate', 10)
    assert (fuel.materials or {})['fuel_service']
    assert fuel.steps[0].action == 'factory_insert'
    assert fuel.steps[0].parameters['role'] == 'input:drill'
    assert fuel.steps[0].parameters['item'] == 'coal'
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
    delivery = next(p for p in science_plans if p.steps[0].action == 'factory_insert'
                    and p.steps[0].parameters.get('role') == 'utility:lab'
                    and p.steps[0].parameters.get('item') == PACK)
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
    assert not any(p.steps[0].action == 'factory_insert'
                   and p.steps[0].parameters.get('role') == 'utility:lab'
                   and p.steps[0].parameters.get('item') == PACK for p in later_plans)
    resumed_maintenance = InputRoutePlanner(
        loop.catalog, without_packs, 'rocket_launch')._need('iron-plate', 10)
    assert (resumed_maintenance.materials or {})['fuel_service']
    assert without_packs.for_jev() == later_view
    assert backend.state == state_before_compile
    assert calls == []
