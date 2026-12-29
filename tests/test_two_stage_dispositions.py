"""Recovery validates evidence produced at each strict decision boundary."""
from copy import deepcopy
import json

import pytest

from jev_factorio import two_stage_decision as protocol
from jev_factorio.provider_health import ProviderBlocked
from test_two_stage_decision import Client, prepared, run


def roundtrip(row):
    return json.loads(json.dumps(row))


def assert_refused(row):
    client = Client()
    commits = []
    observations = []
    with pytest.raises(ValueError):
        protocol.advance(roundtrip(row), client, commit=commits.append,
                         fresh_native_digest=lambda: observations.append(True))
    assert client.calls == []
    assert commits == []
    assert observations == []


class FailureClient(Client):
    def __init__(self, phase, kind):
        super().__init__()
        self.phase, self.kind = phase, kind

    def evaluate(self, state, questions):
        if state['decision_phase']['phase'] == self.phase:
            self.calls.append((deepcopy(state), deepcopy(questions)))
            if self.kind == 'provider':
                raise ProviderBlocked({'category': 'rate_limit'}, called=True)
            return {}
        return super().evaluate(state, questions)


@pytest.mark.parametrize('phase', ['assessment', 'choice'])
@pytest.mark.parametrize('kind', ['provider', 'invalid'])
def test_failure_records_roundtrip_and_reject_contradictory_evidence(phase, kind):
    record = prepared()
    _, rows = run(record, FailureClient(phase, kind))
    saved = roundtrip(rows[-1])
    assert saved['outcome'] == ('provider_blocked' if kind == 'provider' else 'invalid_answer')
    protocol.validate(saved, record['binding']['session_id'], 'bootstrap_mining')
    client = Client()
    result, commits = run(saved, client)
    assert result.plan_id is None and not client.calls and not commits

    _, good_rows = run(record, Client())
    selected = good_rows[-1]
    changed = deepcopy(saved)
    if phase == 'assessment':
        changed['assessment'] = selected['assessment']
    else:
        changed['choice'] = selected['choice']
    assert_refused(changed)
    changed = deepcopy(saved)
    changed['provider'] = None if kind == 'provider' else {'category': 'rate_limit'}
    assert_refused(changed)


def test_selected_and_pending_cannot_carry_provider_evidence():
    record = prepared()
    _, rows = run(record, Client())
    for row in rows:
        changed = deepcopy(row)
        changed['provider'] = {'category': 'rate_limit'}
        assert_refused(changed)


def test_request_rejection_requires_only_saved_assessment(monkeypatch):
    record = prepared()
    original = protocol.choice_request
    def reject(row):
        raise ValueError('choice request exceeds budget')
    with monkeypatch.context() as patch:
        patch.setattr(protocol, 'choice_request', reject)
        _, rows = run(record, Client())
    saved = roundtrip(rows[-1])
    assert saved['outcome'] == 'request_rejected'
    protocol.validate(saved, record['binding']['session_id'], 'bootstrap_mining')
    _, good_rows = run(record, Client())
    for key in ('assessment', 'choice_request', 'choice'):
        changed = deepcopy(saved)
        changed[key] = None if key == 'assessment' else good_rows[-1][key]
        assert_refused(changed)
    assert protocol.choice_request is original


@pytest.mark.parametrize('changed_at', [1, 2, 3, 4, 5])
def test_stale_records_preserve_evidence_at_every_freshness_check(changed_at):
    record = prepared()
    calls = 0
    def native():
        nonlocal calls
        calls += 1
        return 'f' * 64 if calls == changed_at else record['binding']['native_sha256']
    _, rows = run(record, Client(), native=native)
    if changed_at == 5:
        _, resumed = run(rows[-1], Client(), native=native)
        rows += resumed
    saved = roundtrip(rows[-1])
    assert saved['outcome'] == 'stale_evidence'
    assert (saved['assessment'] is not None) == (changed_at >= 2)
    assert (saved['choice_request'] is not None) == (changed_at >= 3)
    assert (saved['choice'] is not None) == (changed_at >= 4)
    protocol.validate(saved, record['binding']['session_id'], 'bootstrap_mining')
    result, commits = run(saved, Client())
    assert result.plan_id is None and commits == []
    changed = deepcopy(saved)
    changed['provider'] = {'category': 'rate_limit'}
    assert_refused(changed)


@pytest.mark.parametrize('outcome', ['all_candidates_rejected', 'model_abstention',
                                     'low_choice_confidence'])
def test_other_settled_outcomes_roundtrip_without_provider(outcome):
    class OutcomeClient(Client):
        def evaluate(self, state, questions):
            answer = super().evaluate(state, questions)
            if outcome == 'all_candidates_rejected' and 'candidate' not in questions:
                for key in answer:
                    if key.endswith('/needs_observation'):
                        answer[key]['noul'] = 0.8
            if outcome == 'model_abstention' and 'candidate' in questions:
                answer['candidate'].update(
                    choice='observe', probabilities={key: float(key == 'observe')
                                                     for key in questions['candidate']['criteria']})
            return answer

    record = prepared()
    _, rows = run(record, OutcomeClient(confidence=0.2))
    saved = roundtrip(rows[-1])
    assert saved['outcome'] == outcome
    protocol.validate(saved, record['binding']['session_id'], 'bootstrap_mining')
    result, commits = run(saved, Client())
    assert result.plan_id is None and commits == []
    changed = deepcopy(saved)
    changed['provider'] = {'category': 'rate_limit'}
    assert_refused(changed)
