"""Offline two-stage regressions for intermediate handcraft evidence."""
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio import two_stage_decision as protocol
from jev_factorio.jev_client import MockJevClient
from jev_factorio.judgments import question_batch
from test_intermediate_craft_usefulness import craft_batch


def prepared_batch():
    state, gear = craft_batch()
    step = gear.steps[0]
    alternative = replace(
        gear, id=gear.id + ':alternative', description='Alternative gear batch',
        steps=(replace(step, parameters={**step.parameters, 'receipt': 'other-test'}),))
    state = deepcopy(state)
    alternate_row = deepcopy(state['candidate_evidence'][gear.id])
    alternate_row['craft_recipe_demand']['native_step']['parameters']['receipt'] = 'other-test'
    alternate_row['craft_dependency'] = None
    state['candidate_evidence'][alternative.id] = alternate_row
    state['decision_protocol'] = protocol.PROTOCOL
    plans = [gear, alternative]
    context, questions, offered = question_batch(state, plans, max_bytes=262144)
    assert offered == plans
    binding = {
        'session_id': state['facts']['session_id'], 'target': 'automation-science-pack',
        'source_revision': {'commit': 'a' * 40, 'source_sha256': 'b' * 64},
        'input_sha256': '1' * 64, 'state_sha256': '2' * 64,
        'frontier_sha256': '3' * 64, 'native_sha256': '4' * 64,
        'confidence_floor': 0.45, 'max_request_bytes': 262144,
    }
    return protocol.prepare(binding=binding, context=context, questions=questions,
                            offered=offered, input_candidate_ids=[p.id for p in plans]), plans


class ScriptedClient(MockJevClient):
    def __init__(self, rejected):
        self.rejected = rejected
        self.requests = []

    def evaluate(self, state, questions):
        # Inspect the same JSON-shaped request that would cross the client boundary.
        request = json.loads(json.dumps({'state': state, 'questions': questions}, allow_nan=False))
        self.requests.append(request)
        state, questions = request['state'], request['questions']
        answers = super().evaluate(state, questions)
        if state['decision_phase']['phase'] == 'assessment':
            for plan_id in self.rejected:
                answers[plan_id + '/useful_progress'] = {
                    'type': 'choice', 'choice': 'unsupported', 'confidence': 0.85,
                    'probabilities': {'useful': 0.15, 'unsupported': 0.85},
                }
        else:
            criteria = questions['candidate']['criteria']
            selected = next(key for key in criteria if key != 'observe')
            answers['candidate'].update(
                choice=selected, confidence=0.9,
                probabilities={key: float(key == selected) for key in criteria})
        return answers


def run_batch(record, client):
    saved = []
    decision = protocol.advance(
        record, client, commit=lambda row: saved.append(deepcopy(row)),
        fresh_native_digest=lambda: record['binding']['native_sha256'])
    return decision, saved


@pytest.mark.parametrize('reject_gear', [True, False])
def test_assessment_guidance_and_filtered_choice(reject_gear):
    record, (gear, alternative) = prepared_batch()
    rejected, accepted = (gear, alternative) if reject_gear else (alternative, gear)
    client = ScriptedClient({rejected.id})
    decision, saved = run_batch(record, client)

    assert len(client.requests) == 2
    assessment = client.requests[0]
    assert assessment['state']['decision_phase']['phase'] == 'assessment'
    assert 'candidate' not in assessment['questions']
    guidance = 'craft_recipe_demand'
    assert guidance in assessment['questions'][gear.id + '/useful_progress']['instructions']
    assert guidance not in assessment['questions'][alternative.id + '/useful_progress']['instructions']
    assert '`craft_dependency` links' not in assessment['questions'][alternative.id + '/useful_progress']['instructions']
    assert assessment['state']['candidate_evidence'][alternative.id]['craft_dependency'] is None

    choice = client.requests[1]
    assert choice['state']['decision_phase']['phase'] == 'choice'
    retained = choice['state']['validated_assessments']
    assert retained[rejected.id]['qualified'] is False
    assert 'no_demonstrated_progress' in retained[rejected.id]['rejections']
    assert retained[rejected.id]['answers']['useful_progress']['choice'] == 'unsupported'
    assert retained[accepted.id]['qualified'] is True
    assert set(choice['questions']['candidate']['criteria']) == {accepted.id, 'observe'}
    assert rejected.id not in choice['state']['candidate_plans']
    assert decision.plan_id == accepted.id
    assert saved[-1]['outcome'] == 'selected'


def test_all_rejected_stops_after_assessment():
    record, plans = prepared_batch()
    client = ScriptedClient({plan.id for plan in plans})
    decision, saved = run_batch(record, client)
    assert len(client.requests) == 1
    assert client.requests[0]['state']['decision_phase']['phase'] == 'assessment'
    assert decision.plan_id is None
    assert saved[-1]['outcome'] == 'all_candidates_rejected'
    assert saved[-1]['choice_request'] is None
    for plan in plans:
        assert 'no_demonstrated_progress' in decision.diagnostics['candidate_rejections'][plan.id]
