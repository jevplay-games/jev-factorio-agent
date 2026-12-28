"""Restart a real campaign between saved choice and outer disposition."""
from copy import deepcopy
import json

import pytest

from jev_factorio import blocked_persistence as persistence
from jev_factorio import two_stage_decision as protocol
from jev_factorio.memory import CampaignMemory
from test_two_stage_controller import LiveClient, campaign


class PowerLoss(BaseException):
    pass


class RecordingClient(LiveClient):
    def __init__(self):
        super().__init__()
        self.loop = None
        self.inputs = []

    def evaluate(self, state, questions):
        self.inputs.append((self.loop.memory.two_stage_decision['binding']['input_sha256'],
                            state['decision_phase']['phase']))
        return super().evaluate(state, questions)


def attempt(memory, input_sha256):
    return persistence.find_attempt(memory, memory.two_stage_decision['binding']['source_revision'],
                                    input_sha256)


@pytest.mark.parametrize('phase', ['choice_received', 'settled'])
@pytest.mark.parametrize('change', ['inventory', 'tick'])
def test_saved_choice_revalidates_before_outer_disposition(tmp_path, monkeypatch, phase, change):
    client = RecordingClient()
    loop, backend, checkpoint = campaign(tmp_path, monkeypatch, client=client)
    client.loop = loop
    save = loop._save

    def stop_after_save():
        save()
        record = loop.memory.two_stage_decision
        if record and record['phase'] == phase:
            raise PowerLoss()

    monkeypatch.setattr(loop, '_save', stop_after_save)
    with pytest.raises(PowerLoss):
        loop.step()

    saved = CampaignMemory.load(checkpoint, backend.session_id, 'bootstrap_mining')
    record = deepcopy(saved.two_stage_decision)
    original_input = record['binding']['input_sha256']
    assert record['phase'] == phase
    assert record['choice']['candidate']['choice'] == 'walk-coal'
    if phase == 'settled':
        assert record['outcome'] == 'selected'
    assert attempt(saved, original_input)['outcome'] == 'pending'
    assert client.inputs == [(original_input, 'assessment'), (original_input, 'choice')]
    assert backend.actions == []

    if change == 'inventory':
        backend.inv['iron-ore'] = 3
    else:
        backend.tick += 100
    resumed_client = RecordingClient()
    resumed, _, _ = campaign(tmp_path, monkeypatch, client=resumed_client,
                             backend=backend, resume=True)
    resumed_client.loop = resumed
    resumed.step()
    assert resumed_client.inputs == []
    saved = CampaignMemory.load(checkpoint, backend.session_id, 'bootstrap_mining')
    if change == 'inventory':
        assert backend.actions == []
        assert saved.two_stage_decision['outcome'] == 'stale_evidence'
        assert attempt(saved, original_input)['outcome'] == 'rejected'
    else:
        assert backend.actions == ['walk_to_coal']
        assert saved.two_stage_decision['outcome'] == 'selected'
        assert attempt(saved, original_input)['outcome'] == 'selected'

    disposition = deepcopy(saved.two_stage_decision)
    reloaded_client = RecordingClient()
    reloaded, _, _ = campaign(tmp_path, monkeypatch, client=reloaded_client,
                              backend=backend, resume=True)
    reloaded_client.loop = reloaded
    reloaded.step()
    after = CampaignMemory.load(checkpoint, backend.session_id, 'bootstrap_mining')
    assert attempt(after, original_input)['outcome'] == ('rejected' if change == 'inventory' else 'selected')
    assert all(input_sha256 != original_input for input_sha256, _ in reloaded_client.inputs)
    if after.two_stage_decision['binding']['input_sha256'] == original_input:
        assert after.two_stage_decision == disposition
    else:
        archive = (reloaded._safety.directory / 'two-stage-decisions' /
                   (protocol.digest(disposition) + '.json'))
        assert json.loads(archive.read_text()) == disposition
    if change == 'inventory' and backend.actions:
        new_input = after.two_stage_decision['binding']['input_sha256']
        assert new_input != original_input
        assert reloaded_client.inputs == [(new_input, 'assessment'), (new_input, 'choice')]
        assert after.two_stage_decision['outcome'] == 'selected'
        assert backend.actions == ['walk_to_coal']
    elif change == 'inventory':
        assert backend.actions == []
    else:
        assert backend.actions == ['walk_to_coal']
