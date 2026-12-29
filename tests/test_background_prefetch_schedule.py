"""Decision-local research scheduling preserves existing prefetch plans."""
from copy import deepcopy

import pytest

from jev_factorio.planning import background_work, scheduling
from test_background_work import science_catalog
from test_craft_jobs import admitted
from test_factory import machine, snapshot


def scenario(case):
    data = science_catalog()
    state = snapshot(tick=1000, inventory={
        'automation-science-pack': 20, 'logistic-science-pack': 20})
    state.factory.update(research='study', research_progress=0)
    state.factory['entities']['utility:lab'] = machine('lab', unit_number=18, input={})
    job = None
    if case == 'none':
        state.factory['entities']['utility:lab']['input'] = {
            'automation-science-pack': 20, 'logistic-science-pack': 20}
    elif case == 'job':
        state.factory['crafting_queue'] = 1
        job = admitted()
        job.outputs = {'automation-science-pack': 10}
        job.baseline = {'automation-science-pack': 20}
    return state, data, job


def transfer_body(item, quantity=20, remaining=100, research='study'):
    receipt = f'1000:factory_insert:utility:lab:{item}'
    return {'id': 'factory:factory_insert:utility:lab', 'goal': 'rocket_launch',
            'description': f'Prefetch research supply: {quantity} {item}. Deliver {quantity} {item} to utility:lab',
            'steps': ({'action': 'factory_insert', 'effect': 'transfer', 'item': '',
                       'threshold': 0, 'costs': {item: quantity}, 'timeout_ticks': 1800,
                       'parameters': {'role': 'utility:lab', 'item': item,
                                      'quantity': quantity, 'receipt': receipt},
                       'verification': None},),
            'materials': {'background_research_prefetch': {
                'schema': 1, 'observed_tick': 1000, 'research': research, 'item': item,
                'quantity': quantity, 'demand': quantity, 'remaining': remaining,
                'receipt': receipt}}}


@pytest.mark.parametrize('case,expected', [
    ('multiple', [transfer_body('automation-science-pack')]),
    ('none', []),
    ('job', [transfer_body('logistic-science-pack')]),
])
def test_one_direct_schedule_preserves_complete_candidate_bodies(monkeypatch, case, expected):
    state, data, job = scenario(case)
    before = deepcopy(state)
    direct_calls, preview_calls = [], []
    direct = background_work.research_schedule
    preview = scheduling.research_schedule

    def count_direct(*args, **kwargs):
        direct_calls.append(kwargs)
        return direct(*args, **kwargs)

    def count_preview(*args, **kwargs):
        preview_calls.append(kwargs)
        return preview(*args, **kwargs)

    monkeypatch.setattr(background_work, 'research_schedule', count_direct)
    monkeypatch.setattr(scheduling, 'research_schedule', count_preview)
    plans = background_work.independent_candidates('rocket_launch', state, data, job)
    assert [plan.to_dict() for plan in plans] == expected
    assert direct_calls == [{'early': job is not None}]
    assert preview_calls  # Future preview performs its own independent evaluation.
    assert state == before


def test_next_observation_recomputes_prefetch_evidence(monkeypatch):
    state, data, _ = scenario('multiple')
    calls = []
    schedule = background_work.research_schedule

    def count(*args, **kwargs):
        calls.append(kwargs)
        return schedule(*args, **kwargs)

    monkeypatch.setattr(background_work, 'research_schedule', count)
    def bodies():
        return [plan.to_dict() for plan in background_work.independent_candidates(
            'rocket_launch', state, data)]

    assert bodies() == [transfer_body('automation-science-pack')]
    state.factory['entities']['utility:lab']['input'].update({
        'automation-science-pack': 4, 'logistic-science-pack': 20})
    assert bodies() == [transfer_body('automation-science-pack', 16)]
    state.factory['entities']['utility:lab']['input']['logistic-science-pack'] = 0
    state.factory['research'] = 'other-study'
    data.technologies['other-study'] = {**data.technologies['study'], 'count': 30,
        'ingredients': [{'name': 'logistic-science-pack', 'amount': 1}]}
    assert bodies() == [transfer_body('logistic-science-pack', remaining=30, research='other-study')]
    assert calls == [{'early': False}] * 3


def test_public_demands_still_computes_its_own_schedule(monkeypatch):
    state, data, _ = scenario('multiple')
    calls = []
    schedule = background_work.research_schedule
    def count(*args, **kwargs):
        calls.append(kwargs)
        return schedule(*args, **kwargs)
    monkeypatch.setattr(background_work, 'research_schedule', count)
    assert background_work.research_demands(state, data) == [
        ('automation-science-pack', 20), ('logistic-science-pack', 20)]
    assert calls == [{'early': False}]
