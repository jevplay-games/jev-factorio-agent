"""Output searches respect the remaining paid service-visit slots."""
from copy import deepcopy

from jev_factorio.planning.output_buffers import OutputBufferPlanner
from jev_factorio.planning.service_visits import service_visit
from jev_factorio.skills import Plan
from test_demand_service import visit_fixture


class CountingPlanner(OutputBufferPlanner):
    def _need(self, item, amount, path=()):
        self.searches.append((item, amount, path))
        return super()._need(item, amount, path)

    def plan(self):
        return self.selected


def case():
    state, data, row, _, first = visit_fixture()
    planner = CountingPlanner(data, state, 'rocket_launch')
    planner._set_focus('iron-plate', 20)
    planner.searches = []
    planner.selected = first
    return state, data, row, planner, first


def test_full_visit_skips_search_and_keeps_ready_work_candidate():
    state, _, row, planner, first = case()
    before = deepcopy(state)
    visit = service_visit(planner, first)
    assert [s.parameters['item'] for s in visit.steps] == ['iron-plate', 'coal', 'iron-ore']
    assert planner.searches == []
    marker = visit.materials['service_visit']
    assert marker['step_budget_exhausted'] is True
    assert marker['rejections'].get('duplicate_or_step_budget', 0) == 0
    assert marker['paid_stock_now'] == {'coal': 50, 'iron-ore': 20}
    assert len({s.parameters['receipt'] for s in visit.steps}) == 3
    assert Plan.from_dict(visit.to_dict()) == visit
    assert state.inventory == before.inventory and state.factory == before.factory
    # The ordinary ready-work candidate path must produce the same visit.
    planner.focus = None
    candidate, = planner.candidates()
    assert candidate == visit
    assert planner.searches == []
    assert candidate.id in state._paid_service_admissions


def test_first_transfer_alone_fills_budget_without_search():
    state, _, _, planner, first = case()
    state._campaign_diagnostics = True
    visit = service_visit(planner, first, max_steps=1)
    assert visit.steps == first.steps
    assert planner.searches == []
    assert visit.materials['service_visit']['step_budget_exhausted'] is True


def test_spare_slot_searches_and_keeps_real_pickup_after_rejected_duplicate():
    state, _, row, planner, _ = case()
    state.factory['entities'][row['source']]['fuel'] = {'coal': 50}
    first = planner._transfer(row['source'], 'iron-ore', 5)
    planner.selected = first
    visit = service_visit(planner, first)
    assert [s.parameters['item'] for s in visit.steps] == ['iron-ore', 'iron-plate']
    assert visit.steps[1].action == 'factory_extract'
    assert planner.searches == [('iron-plate', 20, ())]
    assert visit.materials['service_visit']['rejections']['duplicate_or_step_budget'] == 1
    assert not visit.materials['service_visit'].get('step_budget_exhausted', False)
    planner.searches.clear()
    planner.focus = None
    candidate, = planner.candidates()
    assert candidate == visit
    assert planner.searches == [('iron-plate', 20, ())]


def test_first_pickup_fills_last_slot_before_next_product():
    state, data, row, planner, _ = case()
    state.factory['entities'][row['source']]['fuel'] = {'coal': 50}
    first = planner._transfer(row['source'], 'iron-ore', 5)
    products = data.recipes['iron-plate']['products']
    products.append(dict(products[0]))
    visit = service_visit(planner, first, max_steps=2)
    assert [s.parameters['item'] for s in visit.steps] == ['iron-ore', 'iron-plate']
    assert planner.searches == [('iron-plate', 20, ())]
    assert visit.materials['service_visit']['step_budget_exhausted'] is True
    assert visit.materials['service_visit']['rejections']['duplicate_or_step_budget'] == 1
