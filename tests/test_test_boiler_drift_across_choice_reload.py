"""Boiler telemetry at durable two-stage receipt boundaries (offline)."""
from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio import two_stage_decision as protocol
from jev_factorio.memory import CampaignMemory
from test_two_stage_controller import LiveClient, campaign
from test_two_stage_passive_fluids import PassiveBoilerBackend


class RestartBoilerBackend(PassiveBoilerBackend):
    def __init__(self):
        super().__init__()
        self.change = 'positive'
        self.last_snapshot = None

    def observe(self):
        snapshot = super().observe()
        factory = deepcopy(snapshot.factory)
        boiler = factory['entities']['utility:boiler']
        if self.change == 'empty':
            boiler['fluids']['steam'] = 0
        elif self.change == 'identity':
            boiler['unit_number'] += 1
        self.last_snapshot = replace(snapshot, factory=factory)
        return self.last_snapshot


@pytest.mark.parametrize('phase,first_calls,resume_calls', [
    ('assessment_received', 1, 1),
    ('choice_received', 2, 0),
])
@pytest.mark.parametrize('change', ['positive', 'empty', 'identity'])
def test_boiler_drift_across_persisted_receipt_reload(
        tmp_path, monkeypatch, phase, first_calls, resume_calls, change):
    backend, client = RestartBoilerBackend(), LiveClient()
    loop, _, checkpoint = campaign(tmp_path, monkeypatch, client=client, backend=backend)
    save = loop._save

    class PowerLoss(BaseException):
        pass

    def crash_after_save():
        save()
        record = loop.memory.two_stage_decision
        if record and record['phase'] == phase:
            raise PowerLoss()

    monkeypatch.setattr(loop, '_save', crash_after_save)
    with pytest.raises(PowerLoss):
        loop.step()
    assert len(client.calls) == first_calls
    assert backend.actions == []
    before = deepcopy(backend.last_snapshot)
    saved = CampaignMemory.load(checkpoint, backend.session_id, 'bootstrap_mining')
    record = deepcopy(saved.two_stage_decision)
    attempt = deepcopy(saved.blocked_recovery['attempts'][-1])
    assert record['phase'] == phase and record['outcome'] is None
    assert record['assessment'] is not None
    assert (record['choice'] is not None) == (phase == 'choice_received')
    assert attempt['outcome'] == 'pending'
    assert saved.failures == {'old-plan': 2}
    assert saved.history[0] == {'kind': 'retained', 'marker': 'original history'}

    backend.change = change
    after = backend.observe()
    before_boiler = before.factory['entities']['utility:boiler']
    after_boiler = after.factory['entities']['utility:boiler']
    assert before_boiler['fluids']['steam'] > 0
    expected = deepcopy(before)
    expected.factory['entities']['utility:boiler']['fluids']['steam'] = after_boiler['fluids']['steam']
    if change == 'identity':
        expected.factory['entities']['utility:boiler']['unit_number'] += 1
    assert after == expected
    projection = record['prepared']['context']['native_freshness_projection']
    assert projection == protocol.NON_LAUNCH_PROJECTION
    assert protocol.native_digest(before, projection) == record['binding']['native_sha256']
    assert (protocol.native_digest(after, projection) == record['binding']['native_sha256']) == (change == 'positive')
    if change == 'positive':
        assert after_boiler['fluids']['steam'] > 0
        assert after_boiler['fluids']['steam'] != before_boiler['fluids']['steam']

    resumed_client = LiveClient()
    resumed, _, _ = campaign(tmp_path, monkeypatch, client=resumed_client,
                             backend=backend, resume=True)
    resumed.step()
    final = CampaignMemory.load(checkpoint, backend.session_id, 'bootstrap_mining')
    assert final.failures == saved.failures
    assert final.history[0] == saved.history[0]
    assert final.two_stage_decision['assessment'] == record['assessment']
    assert final.two_stage_decision['binding'] == record['binding']
    if phase == 'choice_received':
        assert final.two_stage_decision['choice'] == record['choice']
    if change == 'positive':
        assert [state['decision_phase']['phase'] for state, _ in resumed_client.calls] == (
            ['choice'] if resume_calls else [])
        assert backend.actions == ['walk_to_coal']
        assert final.two_stage_decision['choice']['candidate']['choice'] == 'walk-coal'
        assert final.two_stage_decision['outcome'] == 'selected'
        assert final.blocked_recovery['attempts'][-1]['outcome'] == 'selected'
    else:
        assert resumed_client.calls == [] and backend.actions == []
        assert final.two_stage_decision['outcome'] == 'stale_evidence'
        assert final.blocked_recovery['attempts'][-1]['outcome'] == 'rejected'
