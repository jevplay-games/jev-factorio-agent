"""Reject strings whose ASCII JSON representation changes their identity."""
import json

import pytest

from jev_factorio.research_log import ResearchLog, RunConfiguration, verify_run


PAIR = '\ud83d\ude00'
SCALAR = '\U0001f600'


@pytest.mark.parametrize(('payload', 'kwargs'), [
    ({'nested': [{PAIR: 1, SCALAR: 2}]}, {}),
    ({'nested': ['prefix' + PAIR + 'suffix']}, {}),
    ({}, {'correlation': {'decision_id': PAIR}}),
    ({}, {'session_id': PAIR}),
])
def test_ambiguous_event_is_refused_without_advancing(tmp_path, payload, kwargs):
    writer = ResearchLog(tmp_path / 'run', RunConfiguration('mock', 'flat', 'jev'),
                         repo_dir=tmp_path, environ={})
    path = writer.run_dir / 'events.jsonl'
    before = path.read_bytes()
    state = (writer._sequence, writer._previous_hash, writer._last_monotonic_ns)
    with pytest.raises(ValueError):
        writer.emit('observation', payload, **kwargs)
    assert path.read_bytes() == before
    assert (writer._sequence, writer._previous_hash, writer._last_monotonic_ns) == state
    event = writer.emit('observation', {'valid': SCALAR})
    assert event['sequence'] == state[0] + 1
    assert event['prev_hash'] == state[1]
    writer.finish()
    assert verify_run(writer.run_dir)['complete']


def test_supplementary_and_isolated_surrogates_round_trip(tmp_path):
    writer = ResearchLog(tmp_path / 'run', RunConfiguration('mock', 'flat', 'jev'),
                         repo_dir=tmp_path, environ={})
    payload = {SCALAR: [SCALAR, '\ud800', '\udc00', '\udc00\ud800', '\ud800x\udc00']}
    event = writer.emit('observation', payload, correlation={'decision_id': SCALAR})
    line = (writer.run_dir / 'events.jsonl').read_bytes().splitlines()[-1]
    assert json.loads(line) == event
    writer.finish()
    assert verify_run(writer.run_dir)['complete']
