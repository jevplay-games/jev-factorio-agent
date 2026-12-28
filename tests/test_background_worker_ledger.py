"""Background workers reuse only the ledger for their current decision."""
from copy import deepcopy
import inspect

import pytest

from jev_factorio.planning.background_work import independent_candidates
from jev_factorio.planning.demand import SupplyLedger
from jev_factorio.planning.input_routes import InputRoutePlanner
from jev_factorio.planning.output_buffers import OutputBufferPlanner
from jev_factorio.planning.ready_work import ReadyWorkPlanner
from test_background_work import science_catalog
from test_craft_jobs import admitted
from test_factory import machine, snapshot


@pytest.mark.parametrize('planner', [ReadyWorkPlanner, OutputBufferPlanner, InputRoutePlanner])
def test_workers_reuse_original_ledger_and_match_ordinary_construction(monkeypatch, planner):
    # A legacy custom constructor deliberately takes the ordinary path.
    class Ordinary(planner):
        def __init__(self, catalog, state, goal):
            super().__init__(catalog, state, goal)

    data = science_catalog()
    state = snapshot(tick=1000, inventory={'automation-science-pack': 2},
                     nearby_resources={'iron-ore': 50, 'copper-ore': 50, 'stone': 50})
    state.factory.update(research='study', research_progress=0, crafting_queue=1)
    state.factory['entities']['utility:lab'] = machine('lab', input={})
    for name in ('input_routes', 'output_buffers'):
        state.factory[name] = {'protocol': 1, 'session_id': state.session_id,
                               'tick': state.tick, 'sources': {}}
    state._campaign_diagnostics = True
    job = admitted()
    job.outputs = {'automation-science-pack': 10}
    job.baseline = {'automation-science-pack': 2}
    captures = []
    decisions = []
    original = SupplyLedger.capture.__func__

    def capture(cls, *args, **kwargs):
        caller = inspect.currentframe().f_back
        if caller.f_code.co_name == '__init__' and caller.f_globals['__name__'] == 'jev_factorio.planning.ready_work':
            captures.append(1)
        if kwargs.get('job') is job:
            decisions.append(original(cls, *args, **kwargs))
            return decisions[-1]
        return original(cls, *args, **kwargs)

    monkeypatch.setattr(SupplyLedger, 'capture', classmethod(capture))
    for changed in (False, True):
        if changed:
            state.tick += 1
            for name in ('input_routes', 'output_buffers'):
                state.factory[name]['tick'] = state.tick
            state.inventory['copper-ore'] = 8
            job.outputs = {'logistic-science-pack': 10}
            job.baseline = {'logistic-science-pack': 0}
        before = deepcopy(state)
        expected = independent_candidates('rocket_launch', state, data, job, Ordinary)
        ordinary_count = len(captures)
        assert ordinary_count > 1
        assert state._background_eligibility['probe_count'] >= 2
        expected_diagnostics = deepcopy(state._background_eligibility)
        if not changed:
            assert any(row['reason'] == 'acknowledged_job_reservation'
                       for row in expected_diagnostics['rejected'])
        captures.clear()
        actual = independent_candidates('rocket_launch', state, data, job, planner)
        assert not captures
        assert actual
        assert state._background_eligibility == expected_diagnostics
        assert [p.to_dict() for p in actual] == [p.to_dict() for p in expected]
        assert all(job.permits(p.steps[0]) and p.steps[0].allowed(state)
                   and not p.steps[0].satisfied(state) for p in actual)
        assert state.inventory == before.inventory and state.factory == before.factory
        captures.clear()

    assert len(decisions) == 4
    assert decisions[1].locked_inventory == {'automation-science-pack': 2}
    assert decisions[3].locked_inventory == {'logistic-science-pack': 0}
    assert decisions[3].carried['copper-ore'] == 8


def test_shared_ledger_does_not_share_mutable_planner_state():
    state, data = snapshot(), science_catalog()
    ledger = SupplyLedger.capture(state, data)
    first = ReadyWorkPlanner(data, state, 'rocket_launch', _decision_ledger=ledger)
    second = ReadyWorkPlanner(data, state, 'rocket_launch', _decision_ledger=ledger)
    first.focus = ('iron-plate', 5)
    first.targets['iron-plate'] = 5
    first.raw_targets['iron-ore'] = 5
    first.demands['iron-plate'] = 5
    first.speculative = True
    assert second.ledger is ledger
    assert second.focus is None and not second.targets and not second.raw_targets
    assert not second.demands and not second.speculative
    assert ReadyWorkPlanner(data, state, 'rocket_launch').ledger is not ledger
