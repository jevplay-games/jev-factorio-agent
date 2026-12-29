"""Process-exit recovery at completed WAL boundaries, not power-loss testing."""

import os
from pathlib import Path
import subprocess
import sys

import pytest

from jev_factorio.provider_decision_wal import (
    MAX_REQUESTS_PER_OBSERVATION,
    NOT_SENT,
    ProviderDecisionIdentity,
    ProviderDecisionWAL,
    WALAmbiguousRequest,
    WALCapacityError,
    WALIdentityConflict,
    WALInvalidTransition,
    WALResponseConsumed,
    canonical_sha256,
)


REQUEST = {"candidate_ids": ["a", "b"], "tick": 17}
RESULT = {
    "answers": {"a": {"rank": 1}, "b": {"rank": 2}},
    "usage": {"input_tokens": 12, "output_tokens": 3},
    "requested_model": "model-v1",
    "resolved_model": "model-v1.1",
}
EXIT_CODE = 73


def identity(index=0, **changes):
    values = dict(session_id="session-a", actor_id="actor-a",
                  observation_id="observation-17", decision_id=f"decision-{index}",
                  provider_id="typesafe", model_id="model-v1",
                  request_id=f"request-{index}")
    values.update(changes)
    return ProviderDecisionIdentity(**values)


def request(index=0):
    return {**REQUEST, "version": index}


def transport(counter):
    # This is a local call counter, with no network or provider client involved.
    with counter.open("a", encoding="utf-8") as stream:
        stream.write("call\n")
        stream.flush()
        os.fsync(stream.fileno())
    return RESULT


def child(path, counter, phase):
    wal = ProviderDecisionWAL.initialize(path)
    if phase == "history":
        for index in range(MAX_REQUESTS_PER_OBSERVATION - 1):
            wal.reserve(identity(index), request(index))
            wal.record_error(identity(index), request(index), "local_admission", NOT_SENT)
        index = MAX_REQUESTS_PER_OBSERVATION - 1
        wal.reserve(identity(index), request(index))
        os._exit(EXIT_CODE)
    wal.reserve(identity(), request())
    if phase == "reserved":
        os._exit(EXIT_CODE)
    wal.mark_may_have_been_sent(identity(), request())
    if phase == "authorized":
        os._exit(EXIT_CODE)
    saved = wal.save_response(identity(), request(), transport(counter))
    if phase == "saved":
        os._exit(EXIT_CODE)
    if phase == "consumed":
        wal.consume_response(identity(), request(), saved.result_sha256)
        os._exit(EXIT_CODE)
    raise AssertionError(phase)


def run_child(tmp_path, phase):
    path, counter = tmp_path / "wal.json", tmp_path / "calls"
    completed = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), str(path), str(counter), phase],
        capture_output=True, text=True, timeout=10,
    )
    assert completed.returncode == EXIT_CODE, completed.stderr
    return path, counter


def calls(counter):
    return counter.read_text(encoding="utf-8").splitlines() if counter.exists() else []


@pytest.mark.parametrize(
    ("phase", "state", "events", "expected_calls"),
    [("reserved", "reserved", 1, 0),
     ("authorized", "may_have_been_sent", 2, 0),
     ("saved", "response_received", 3, 1),
     ("consumed", "consumed", 4, 1)],
)
def test_process_exit_recovers_exact_boundary(tmp_path, phase, state, events, expected_calls):
    path, counter = run_child(tmp_path, phase)
    wal = ProviderDecisionWAL(path)
    record = wal.inspect(identity(), request())
    assert record.identity == identity()
    assert record.request_sha256 == canonical_sha256(request())
    assert record.state == state
    assert record.event_count == events
    assert len(calls(counter)) == expected_calls
    before = path.read_bytes()
    with pytest.raises(WALIdentityConflict):
        wal.inspect(identity(model_id="different-model"), request())
    with pytest.raises(WALIdentityConflict):
        wal.inspect(identity(), request(1))
    assert path.read_bytes() == before

    if phase == "reserved":
        wal.mark_may_have_been_sent(identity(), request())
        assert transport(counter) == RESULT
        with pytest.raises(WALAmbiguousRequest):
            wal.mark_may_have_been_sent(identity(), request())
        assert len(calls(counter)) == 1
    elif phase == "authorized":
        with pytest.raises(WALAmbiguousRequest):
            wal.recover_response(identity(), request())
        with pytest.raises(WALAmbiguousRequest):
            wal.mark_may_have_been_sent(identity(), request())
        assert path.read_bytes() == before
        assert calls(counter) == []
    elif phase == "saved":
        replay = wal.recover_response(identity(), request())
        assert replay == record
        assert replay.result == RESULT
        assert replay.result_sha256 == canonical_sha256(RESULT)
        with pytest.raises(WALInvalidTransition):
            wal.mark_may_have_been_sent(identity(), request())
        wal.consume_response(identity(), request(), replay.result_sha256)
        with pytest.raises(WALResponseConsumed):
            wal.recover_response(identity(), request())
        assert len(calls(counter)) == 1
    else:
        assert record.result == RESULT
        assert record.result_sha256 == canonical_sha256(RESULT)
        with pytest.raises(WALResponseConsumed):
            wal.recover_response(identity(), request())
        with pytest.raises(WALInvalidTransition):
            wal.mark_may_have_been_sent(identity(), request())
        assert path.read_bytes() == before
        assert len(calls(counter)) == 1


def test_process_exit_preserves_actor_exclusion_and_observation_budget(tmp_path):
    path, counter = run_child(tmp_path, "history")
    wal = ProviderDecisionWAL(path)
    last = MAX_REQUESTS_PER_OBSERVATION - 1
    for index in range(last):
        record = wal.inspect(identity(index), request(index))
        assert record.identity == identity(index)
        assert record.state == "failed"
    assert wal.inspect(identity(last), request(last)).state == "reserved"
    before = path.read_bytes()
    with pytest.raises(WALCapacityError, match="Actor already"):
        wal.reserve(identity(100, observation_id="next-observation"), request(100))
    assert path.read_bytes() == before
    other = identity(101, actor_id="actor-b")
    assert wal.reserve(other, request(101)).state == "reserved"
    wal.record_error(identity(last), request(last), "local_admission", NOT_SENT)
    before = path.read_bytes()
    with pytest.raises(WALCapacityError, match="budget"):
        wal.reserve(identity(102), request(102))
    assert path.read_bytes() == before
    assert wal.reserve(identity(103, observation_id="next-observation"), request(103)).state == "reserved"
    assert calls(counter) == []


if __name__ == "__main__":
    child(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
