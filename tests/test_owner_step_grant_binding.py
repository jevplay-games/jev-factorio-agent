"""Grant acceptance binds the exact private JSON reviewed at the gate."""
import hashlib
import json

import pytest

from jev_factorio.loop import AgentLoop
from jev_factorio.owner_step_gate import StepGateClosed
from test_owner_step_gate import gate_fixture, _grant


def _write_grant(gate, transform):
    request = gate.directory / 'step-0001-request.json'
    _grant(request)
    path = gate.directory / 'step-0001-grant.json'
    path.write_bytes(transform(path.read_bytes()))


@pytest.mark.parametrize('transform', [
    lambda raw: raw.replace(b'"sequence": 1', b'"sequence": true'),
    lambda raw: raw.replace(b'"sequence": 1', b'"sequence": 1.0'),
    lambda raw: raw.replace(b'"sequence": 1', b'"sequence": 1, "sequence": 1'),
    lambda raw: raw.replace(b'"decision": "continue"',
                            b'"decision": "deny", "decision": "continue"'),
    lambda raw: raw.replace(b'"session_id": "session"', b'"session_id": ["session"]'),
    lambda raw: b'[]',
    lambda raw: b'{',
])
def test_invalid_grant_does_not_accept_or_continue(gate_fixture, transform):
    make_gate, loop, _ = gate_fixture
    calls = []
    loop.step = lambda: calls.append('step') or {'verified': True, 'status': 'running'}
    loop.tick_seconds = 0
    loop.terminal = False
    gate = make_gate(sleep=lambda _: _write_grant(gate, transform))
    with pytest.raises(StepGateClosed):
        AgentLoop.run(loop, steps=2, after_step=gate)
    assert calls == ['step']
    assert not (gate.directory / 'step-0001-accepted.json').exists()


@pytest.mark.parametrize('change', ['replace', 'reorder', 'remove'])
def test_grant_changed_during_final_native_readback_stops(gate_fixture, change):
    make_gate, loop, _ = gate_fixture
    calls = []
    steps = []
    loop.step = lambda: steps.append('step') or {'verified': True, 'status': 'running'}
    loop.tick_seconds = 0
    loop.terminal = False

    def native(_):
        calls.append(True)
        if len(calls) == 2:
            grant = gate.directory / 'step-0001-grant.json'
            if change == 'remove':
                grant.unlink()
            elif change == 'replace':
                grant.unlink()
                grant.write_text('{}')
                grant.chmod(0o600)
            else:
                data = json.loads(grant.read_bytes())
                grant.write_text(json.dumps(dict(reversed(list(data.items())))))
        return {'qualified': True, 'session_id': 'session',
                'native_installation': {'profile': 'p'}}

    gate = make_gate(sleep=lambda _: _grant(gate.directory / 'step-0001-request.json'),
                     native_readback=native)
    with pytest.raises(StepGateClosed):
        AgentLoop.run(loop, steps=2, after_step=gate)
    assert len(calls) == 2
    assert steps == ['step']
    assert not (gate.directory / 'step-0001-accepted.json').exists()


def test_reordered_valid_grant_records_digest_of_validated_bytes(gate_fixture):
    make_gate, loop, _ = gate_fixture
    def reverse(raw):
        data = json.loads(raw)
        return json.dumps(dict(reversed(list(data.items()))), indent=2).encode()

    gate = make_gate(sleep=lambda _: _write_grant(gate, reverse))
    assert gate(loop, 1, {'verified': True, 'status': 'running'}) is True
    grant = (gate.directory / 'step-0001-grant.json').read_bytes()
    accepted = json.loads((gate.directory / 'step-0001-accepted.json').read_text())
    assert accepted['grant_sha256'] == hashlib.sha256(grant).hexdigest()
