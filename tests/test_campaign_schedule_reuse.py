"""Record diagnostics reuse only the schedule for their current snapshot."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from jev_factorio.campaign_controller import campaign_loop_type
from jev_factorio.planning import scheduling
from test_campaign_supply_progress import measured
from test_deadline_scheduling import scenario


class Base:
    def __init__(self, state, catalog):
        self.state, self.catalog = state, catalog
        self.backend = SimpleNamespace()
        self.memory = SimpleNamespace(active_plan=None, capital_investment=None, failures={},
                                      step_index=0, pending=None, history=[], status='running')
        self.provenance = {}
        self._phases = []

    def _observe_snapshot(self):
        return self.state

    def _record_extras(self):
        return {}

    def _record(self, before, action, outcome, after=None, verified=False):
        return self._record_extras()


def make_loop(state, catalog):
    return campaign_loop_type(Base)(state, catalog)


@pytest.mark.parametrize('case,reason', [
    ('full', 'current_research_fully_fed'),
    ('partial', 'current_research_not_fully_fed'),
    ('empty', 'no_current_research'),
    ('measured', 'measured_coverage_margin_collection_only'),
    ('history', 'insufficient_verified_replenishment_history'),
    ('margin', 'current_coverage_margin'),
])
def test_record_extras_matches_scheduling_and_calls_it_once(monkeypatch, case, reason):
    state, catalog = scenario(available=100 if case == 'full' else 20, energy=3600)
    if case == 'empty':
        state.factory['research'] = ''
    if case in {'measured', 'history', 'margin'}:
        state._coverage_margin_lookahead = True
        state._measured_replenishment = {'red': measured(state, 100000 if case == 'margin' else 100,
                                                         1 if case == 'history' else 2)}
    expected_schedule = scheduling.research_schedule(state, catalog)
    expected_eligibility = scheduling.future_research_eligibility(state, catalog)
    assert expected_eligibility['reason'] == reason
    original = scheduling.research_schedule
    calls = []

    def counted(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(scheduling, 'research_schedule', counted)
    loop = make_loop(state, catalog)
    loop._campaign_snapshot = state
    supply = loop._record_extras()['research_supply']
    assert len(calls) == 1
    assert supply['schedule'] == expected_schedule
    assert supply['lookahead'] == expected_eligibility
    assert supply['schedule'] is not supply['lookahead']['supplies']
    if supply['schedule']:
        supply['schedule'][0]['item'] = 'changed'
        assert supply['lookahead'] == expected_eligibility
        supply['lookahead']['supplies'][0]['available'] = -1
        assert supply['schedule'][0]['available'] == expected_schedule[0]['available']


def test_nested_rows_are_independent(monkeypatch):
    state, catalog = scenario()
    original = scheduling.research_schedule

    def nested(*args, **kwargs):
        rows = original(*args, **kwargs)
        rows[0]['nested'] = {'values': [1]}
        return rows

    monkeypatch.setattr(scheduling, 'research_schedule', nested)
    loop = make_loop(state, catalog)
    loop._campaign_snapshot = state
    supply = loop._record_extras()['research_supply']
    supply['schedule'][0]['nested']['values'].append(2)
    assert supply['lookahead']['supplies'][0]['nested']['values'] == [1]
    supply['lookahead']['supplies'][0]['nested']['values'].append(3)
    assert supply['schedule'][0]['nested']['values'] == [1, 2]


def test_observations_remain_fresh_and_other_evaluations_stay_separate(monkeypatch):
    state, catalog = scenario(available=0)
    loop = make_loop(state, catalog)
    original = scheduling.research_schedule
    calls = []

    def counted(*args, **kwargs):
        calls.append(args[0].factory['research'])
        return original(*args, **kwargs)

    monkeypatch.setattr(scheduling, 'research_schedule', counted)
    observed = loop._observe_snapshot()
    assert len(calls) == 1  # demand history
    first = deepcopy(loop._record(observed, 'observe', 'ok')['research_supply'])
    assert len(calls) == 3  # progress monitor and record diagnostics
    assert first['schedule'][0]['available'] == 0
    state = deepcopy(state)
    state.tick += 1
    state.factory['entities']['utility:lab']['input']['red'] = 100
    loop.state = state
    observed = loop._observe_snapshot()
    second = loop._record(observed, 'observe', 'ok')['research_supply']
    assert len(calls) == 6
    assert second['lookahead']['reason'] == 'current_research_fully_fed'
    assert second['schedule'][0]['available'] == 100
    state = deepcopy(state)
    state.tick += 1
    state.factory['research'] = ''
    loop.state = state
    observed = loop._observe_snapshot()
    third = loop._record(observed, 'observe', 'ok')['research_supply']
    assert len(calls) == 9
    assert third['schedule'] == []
    assert third['lookahead']['reason'] == 'no_current_research'
    assert first['schedule'][0]['available'] == 0


@pytest.mark.parametrize('missing', ['catalog', 'snapshot'])
def test_missing_catalog_or_snapshot_preserves_shape_without_scheduling(monkeypatch, missing):
    state, catalog = scenario()
    loop = make_loop(state, None if missing == 'catalog' else catalog)
    loop._campaign_snapshot = None if missing == 'snapshot' else state
    monkeypatch.setattr(scheduling, 'research_schedule', lambda *args: pytest.fail('unexpected schedule'))
    supply = loop._record_extras()['research_supply']
    assert supply['schedule'] == []
    assert supply['lookahead'] == {'reason': 'no_catalog'}


def test_conflicting_aliases_preserve_history_and_report_unavailable_supply():
    from jev_factorio.planning.demand import SupplyAliasConflict

    state, catalog = scenario(available=0)
    loop = make_loop(state, catalog)
    loop.memory.pending = {'dispatch': 'awaiting receipt'}
    loop.memory.active_plan = {'id': 'tracked'}
    loop._observe_snapshot()
    pending_history = deepcopy(loop._supply_history.pending)
    assert 'red' in pending_history
    original = state.factory['entities']['recipe:iron-plate']
    alias = deepcopy(original)
    alias['output'] = {'iron-plate': 4}
    state.factory['entities']['alias:iron-plate'] = alias
    state.tick += 1

    observed = loop._observe_snapshot()
    assert loop._supply_history.pending == pending_history
    assert loop.memory.pending == {'dispatch': 'awaiting receipt'}
    assert loop.memory.active_plan == {'id': 'tracked'}
    record = loop._record(observed, 'factory_wait', 'waiting')
    assert record['campaign_progress']['starved_science'] is None
    assert record['campaign_progress']['supply_unavailable_reason'] == SupplyAliasConflict.reason
    assert record['research_supply']['schedule'] is None
    assert record['research_supply']['lookahead'] == {
        'eligible': False, 'reason': SupplyAliasConflict.reason, 'supplies': None}

    del state.factory['entities']['alias:iron-plate']
    state.tick += 1
    loop._observe_snapshot()
    assert loop._supply_history.pending == pending_history
    record = loop._record(state, 'observe', 'ok')
    assert record['campaign_progress']['starved_science'] == ['red']
    assert record['campaign_progress']['supply_unavailable_reason'] is None
    assert record['research_supply']['schedule'][0]['item'] == 'red'


@pytest.mark.parametrize('available, alias_available', [(100, 0), (0, 100)])
def test_conflicting_lab_inputs_block_coverage_in_either_role(available, alias_available):
    from jev_factorio.planning.demand import SupplyAliasConflict

    state, catalog = scenario(available=available)
    entities = state.factory['entities']
    entities['alias:lab'] = dict(entities['utility:lab'], input={'red': alias_available})
    loop = make_loop(state, catalog)
    observed = loop._observe_snapshot()
    record = loop._record(observed, 'observe', 'ok')

    assert record['research_supply']['lookahead'] == {
        'eligible': False, 'reason': SupplyAliasConflict.reason, 'supplies': None}
    assert record['research_supply']['schedule'] is None
    assert record['campaign_progress']['starved_science'] is None
    assert record['campaign_progress']['supply_unavailable_reason'] == SupplyAliasConflict.reason


@pytest.mark.parametrize('available', [100, 0])
def test_invalid_supply_preserves_history_and_disables_lookahead(available):
    state, catalog = scenario(available=0)
    loop = make_loop(state, catalog)
    loop._observe_snapshot()
    pending = deepcopy(loop._supply_history.pending)
    assert 'red' in pending
    entities = state.factory['entities']
    entities['utility:lab']['input']['red'] = available
    entities['recipe:iron-plate']['output'] = {'iron-plate': 2**53 + 1}
    state.tick += 1
    observed = loop._observe_snapshot()
    assert loop._supply_history.pending == pending
    record = loop._record(observed, 'observe', 'ok')
    assert record['research_supply']['schedule'] is None
    assert record['research_supply']['lookahead'] == {
        'eligible': False, 'reason': 'Invalid supply evidence', 'supplies': None}
    assert record['campaign_progress']['starved_science'] is None
    assert record['campaign_progress']['supply_unavailable_reason'] == 'Invalid supply evidence'
    with pytest.raises(ValueError, match='Invalid supply evidence'):
        scheduling.research_schedule(state, catalog)
