"""Physical JSONL boundaries control dashboard wait reconstruction."""
import pytest

from jev_factorio.dashboard import Monitor, SCHEMA, Tail
from jev_factorio.wait_record_codec import (
    Encoder, MARKER, MAX_REFERENCE_BYTES, MAX_REFERENCE_ROWS, encode_line,
)


def rows(legacy):
    def record(tick):
        return {"session_id": "s", "process_id": 123,
                "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
                "tick": tick, "action": "observe", "decision": {"source": "jev"},
                "state": {"tick": tick, "session_id": "s", "facts": ["ore"] * 1000},
                "model_call": False,
                "persistent_recovery": {"phase": "waiting_for_changed_game_evidence"}}

    def wrap(tick):
        if legacy:
            return record(tick)
        return {"schema": SCHEMA, "run_id": "run", "seq": tick, "stage": 7,
                "time": 1000 + tick, "kind": "decision_recorded",
                "data": {"record": record(tick)}}

    encoder = Encoder("gameplay" if legacy else "dashboard")
    first = encoder.prepare(wrap(1), wait=False)
    first_line = encode_line(first)
    encoder.commit(first, len(first_line))
    delta = encoder.prepare(wrap(2), wait=True)
    assert delta.is_delta and MARKER in delta.wire
    return first_line, encode_line(delta), encode_line(encoder.prepare(wrap(3), wait=False))


def poll_all(monitor):
    while True:
        monitor.poll()
        if monitor.tail.status == "following":
            break


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("split", [False, True])
def test_corrupt_boundary_stays_between_anchor_and_delta(tmp_path, legacy, split):
    anchor, delta, later = rows(legacy)
    path = tmp_path / "log"
    path.write_bytes(anchor if split else anchor + b"broken\n" + delta)
    monitor = Monitor(path, legacy=legacy)
    poll_all(monitor)
    if split:
        assert monitor.view.get("decision") is not None
        with path.open("ab") as stream:
            stream.write(b"broken\n" + delta)
        poll_all(monitor)
    assert monitor.reconstruction_status == "gap"
    assert monitor.view.get("decision") is None
    assert monitor.tail.invalid == 1
    with path.open("ab") as stream:
        stream.write(later)
    poll_all(monitor)
    assert monitor.reconstruction_status == "ok"
    assert monitor.view.get("decision") is not None


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("outside", [False, True])
@pytest.mark.parametrize("window", ["rows", "bytes"])
def test_blank_lines_count_toward_retention(tmp_path, legacy, outside, window):
    anchor, delta, _ = rows(legacy)
    if window == "rows":
        blanks = b" \n" * (MAX_REFERENCE_ROWS - 1 + outside)
    else:
        size = MAX_REFERENCE_BYTES - len(anchor) - len(delta) + outside
        # Individual physical lines stay below the tail's read limit.
        blanks = (b" " * (size // 3 - 1) + b"\n") * 2
        blanks += b" " * (size - len(blanks) - 1) + b"\n"
    path = tmp_path / "log"
    path.write_bytes(anchor + blanks + delta)
    monitor = Monitor(path, legacy=legacy)
    poll_all(monitor)
    assert monitor.tail.invalid == 0
    assert monitor.reconstruction_status == ("gap" if outside else "ok")
    assert (monitor.view.get("decision") is None) == outside


def test_tail_public_rows_sizes_and_partial_line(tmp_path):
    path = tmp_path / "log"
    path.write_bytes(b'{"a":1}\n \t\nno\n{"b":')
    tail = Tail(path)
    assert tail.poll() == [{"a": 1}]
    assert tail.last_sizes == [8] and tail.invalid == 1
    with path.open("ab") as stream:
        stream.write(b'2}\n')
    assert tail.poll() == [{"b": 2}]
    assert tail.last_sizes == [8] and tail.invalid == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_multiple_gaps_and_later_anchor_in_one_poll(tmp_path, legacy):
    anchor, delta, later = rows(legacy)
    path = tmp_path / "log"
    path.write_bytes(anchor + b"bad\n" + delta + later + b"bad again\n")
    monitor = Monitor(path, legacy=legacy)
    poll_all(monitor)
    assert monitor.tail.invalid == 2
    assert monitor.reconstruction_status == "gap"
    assert monitor.view.get("decision") is None
    with path.open("ab") as stream:
        stream.write(later if legacy else later.replace(b'"seq":3', b'"seq":4'))
    poll_all(monitor)
    assert monitor.reconstruction_status == "ok"
    assert monitor.view.get("decision") is not None
