"""Rejected full rows cannot re-establish a dashboard wait anchor."""
import pytest

from jev_factorio.dashboard import Monitor, SCHEMA
from jev_factorio.wait_record_codec import Encoder, MARKER, encode_line


def record(tick, decision):
    return {"session_id": "s", "process_id": 123,
            "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
            "tick": tick, "action": "observe", "decision": decision,
            "state": {"tick": tick, "session_id": "s", "facts": ["ore"] * 1000},
            "model_call": False,
            "persistent_recovery": {"phase": "waiting_for_changed_game_evidence"}}


def event(seq, decision, stage=7):
    return {"schema": SCHEMA, "run_id": "run", "seq": seq, "stage": stage,
            "time": 1000 + seq, "kind": "decision_recorded",
            "data": {"record": record(seq, decision)}}


def pair(full, wait, legacy):
    encoder = Encoder("gameplay" if legacy else "dashboard")
    first = encoder.prepare(full, wait=False)
    first_line = encode_line(first)
    encoder.commit(first, len(first_line))
    second = encoder.prepare(wait, wait=True)
    assert second.is_delta and MARKER in second.wire
    return first_line, encode_line(second)


def append(path, data):
    with path.open("ab") as stream:
        stream.write(data)


@pytest.mark.parametrize("case", ["stage", "sequence", "legacy"])
@pytest.mark.parametrize("split", [False, True])
def test_rejected_anchor_does_not_recover_gap(tmp_path, case, split):
    legacy = case == "legacy"
    old = record(5, "old") if legacy else event(5, "old")
    if legacy:
        bad = record(6, "rejected")
        del bad["action"]
        dependent = record(7, "rejected wait")
        fresh, fresh_wait = record(8, "fresh"), record(9, "fresh wait")
    else:
        bad = event(6 if case == "stage" else 4, "rejected",
                    stage=9 if case == "stage" else 7)
        dependent = event(7, "rejected wait")
        fresh, fresh_wait = event(8, "fresh"), event(9, "fresh wait")
    bad_line, bad_wait = pair(bad, dependent, legacy)
    fresh_line, good_wait = pair(fresh, fresh_wait, legacy)
    path = tmp_path / "stream.jsonl"
    path.write_bytes(encode_line(Encoder("gameplay" if legacy else "dashboard").prepare(old, wait=False)))
    monitor = Monitor(path, legacy=legacy)
    monitor.poll()
    assert monitor.view["decision"] == "old"

    # Keep an incomplete line across polls in the split case.
    if split:
        append(path, b"broken\n" + bad_line[:20])
        monitor.poll()
        assert monitor.reconstruction_status == "gap"
        assert monitor.view.get("decision") is None
        assert monitor.tail.pending == bad_line[:20]
        append(path, bad_line[20:])
        monitor.poll()
        assert monitor.reconstruction_status == "gap"
        assert monitor.view.get("decision") is None
        assert monitor.rejected == 1
        append(path, bad_wait)
    else:
        append(path, b"broken\n" + bad_line + bad_wait)
    monitor.poll()
    assert monitor.tail.invalid == 1
    assert monitor.rejected == 2
    assert monitor.reconstruction_status == "gap"
    assert monitor.view.get("reconstruction_status") == "gap"
    assert monitor.view.get("state") == {}
    assert monitor.view.get("decision") is None
    assert "persistent_recovery" not in monitor.view
    assert (monitor._legacy_decoder if legacy else monitor._dashboard_decoder).anchor is None

    append(path, fresh_line + good_wait)
    monitor.poll()
    assert monitor.reconstruction_status == "ok"
    assert monitor.view["reconstruction_status"] == "ok"
    assert monitor.view["decision"] == "fresh wait"
    assert monitor.view["state"]["tick"] == 9
    assert monitor.rejected == 2


def test_nondecision_events_preserve_accepted_anchor(tmp_path):
    full, wait = pair(event(1, "anchor"), event(4, "wait"), False)
    encoder = Encoder("dashboard")
    def line(row):
        return encode_line(encoder.prepare(row, wait=False, anchor_candidate=False))
    invalid = {"schema": SCHEMA, "run_id": "run", "seq": 2, "stage": 9,
               "time": 1002, "kind": "cycle_started", "data": {}}
    valid = dict(invalid, stage=2, seq=3)
    path = tmp_path / "stream.jsonl"
    path.write_bytes(full + line(invalid) + line(valid) + wait)
    monitor = Monitor(path)
    monitor.poll()
    assert monitor.rejected == 1
    assert monitor.reconstruction_status == "ok"
    assert monitor.view["decision"] == "wait"
