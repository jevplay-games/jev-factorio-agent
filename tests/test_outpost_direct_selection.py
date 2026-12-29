"""Offline selection of the planner's direct alternative to an outpost."""
from copy import deepcopy

import pytest

from jev_factorio.jev_client import MockJevClient
from jev_factorio.judgments import question_batch, select_plan
from jev_factorio.planning.decision_support import scheduling_context
from test_mining_outposts import native_direct_parent_demand_plans
from test_outpost_objective_binding import frontier


def test_replanned_v39_copper_gather_keeps_observed_site():
    snapshot, loop, state, parent, gather = frontier(legacy=False)
    expected = {'resource': 'copper-ore', 'quantity': 50,
                'site': state['facts']['factory']['fair_resource_targets']['copper-ore']}
    assert gather.steps[0].parameters == expected
    assert gather.steps[0].allowed(snapshot)
    packet, _, offered = question_batch(state, [parent, gather], max_bytes=48000)
    assert offered == [parent, gather]
    assert packet['candidate_plans'][gather.id]['steps'][0]['parameters'] == expected
    assert loop.backend.calls == []


class DirectChoice(MockJevClient):
    def __init__(self, direct_id, investment_id, *, confidence=0.9, useful=True):
        self.direct_id = direct_id
        self.investment_id = investment_id
        self.confidence = confidence
        self.useful = useful
        self.calls = []

    def evaluate(self, state, questions):
        self.calls.append((deepcopy(state), deepcopy(questions)))
        answers = super().evaluate(state, questions)
        answers['candidate'] = {
            'type': 'choice', 'choice': self.direct_id,
            'probabilities': {self.direct_id: 0.9, self.investment_id: 0.08,
                              'observe': 0.02},
            'confidence': self.confidence,
        }
        answers[self.direct_id + '/useful_progress'] = {
            'type': 'choice', 'choice': 'useful' if self.useful else 'unsupported',
            'probabilities': {'useful': 0.9 if self.useful else 0.2,
                              'unsupported': 0.1 if self.useful else 0.8},
            'confidence': 0.9,
        }
        benefit = answers[self.investment_id + '/benefit']
        benefit.update(score=0.0, probabilities={'0': 1.0, '1': 0.0, '2': 0.0})
        return answers


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('case', ['selected', 'low_confidence', 'unsupported'])
def test_direct_gather_selection_and_authorization(reverse, case):
    state, catalog, investment, plans = native_direct_parent_demand_plans()
    assert len(plans) == 2 and plans[0].id == investment.id
    direct = plans[1]
    before_state, before_direct = deepcopy(state), deepcopy(direct.to_dict())
    if reverse:
        plans = list(reversed(plans))
    context = {'facts': state.for_jev(),
               **scheduling_context(state, catalog, plans, 'rocket_launch')}
    batch = question_batch(context, plans, max_bytes=48000)
    assert [p.id for p in batch[2]] == [p.id for p in plans]
    client = DirectChoice(direct.id, investment.id,
                          confidence=0.34 if case == 'low_confidence' else 0.9,
                          useful=case != 'unsupported')
    decision = select_plan(client, context, plans, prepared_batch=batch)

    assert len(client.calls) == 1 and decision.model_called
    assert client.calls[0] == (batch[0], batch[1])
    assert decision.answers['candidate']['choice'] == direct.id
    assert decision.diagnostics['candidate_rejections'][investment.id] == ['low_benefit_confidence']
    assert decision.diagnostics['usefulness_gate'][direct.id]['passed'] is (case != 'unsupported')
    assert state == before_state and direct.to_dict() == before_direct
    if case == 'selected':
        assert decision.plan_id == direct.id and decision.diagnostics['outcome'] == 'selected'
        selected = next(p for p in batch[2] if p.id == decision.plan_id)
        assert selected is direct and selected.to_dict() == before_direct
        step = selected.steps[0]
        assert step.action == 'factory_gather' and step.item == 'iron-ore'
        assert step.parameters == {'resource': 'iron-ore', 'quantity': 41,
                                   'site': state.factory['fair_resource_targets']['iron-ore']}
        assert step.threshold == 41 and step.allowed(state) and not step.satisfied(state)
        assert selected.materials['local_objective'] == {
            'item': 'pipe', 'inventory_target': 41, 'ultimate_goal': 'rocket_launch'}
        marker = selected.materials['direct_alternative_to_proposed_outpost']
        assert marker['resource'] == 'iron-ore' and marker['requested_amount'] == 20
        assert marker['investment_plan_id'] == investment.id
        assert 'site:{"name":"iron-ore","position":{"x":5.0,"y":0.0},"surface_index":1}' in selected.id
        assert all(s.action != 'factory_outpost_build' for s in selected.steps)
        assert state.factory['mining_outposts']['sources']['iron-ore']['parts'] == {}
    else:
        assert decision.plan_id is None and decision.source == 'observe'
        assert decision.diagnostics['outcome'] == (
            'low_choice_confidence' if case == 'low_confidence' else 'all_candidates_rejected')
        if case == 'unsupported':
            assert decision.diagnostics['candidate_rejections'][direct.id] == ['no_demonstrated_progress']
