"""Prepared wait records retain a coherent snapshot of caller-owned JSON."""
import copy
from io import BytesIO

import pytest

from jev_factorio.wait_record_codec import Encoder, decode_jsonl, encode_line, iter_stream


def row(channel, tick, scope="original"):
    record = {
        "session_id": "session", "process_id": 12,
        "code_revision": {"commit": "abc", "source_sha256": "def",
                          "metadata": {"branch": scope}},
        "target": {"route": [scope]}, "policy": {"name": scope},
        "state": {"tick": tick, "large": ["unchanged observation"] * 500},
        "evidence": {"changed_list": [{"value": tick}]},
    }
    if channel == "gameplay":
        return record
    return {"schema": "jev.dashboard.v1", "run_id": "run",
            "kind": "decision_recorded", "data": {"record": record}}


def record_of(channel, value):
    return value if channel == "gameplay" else value["data"]["record"]


@pytest.mark.parametrize("channel", ["gameplay", "dashboard"])
@pytest.mark.parametrize("mutation_time", ["before_encoding", "before_commit"])
def test_prepared_snapshot_survives_caller_mutation(channel, mutation_time):
    encoder = Encoder(channel)
    lines, expected = [], []
    for tick in (1, 2, 3):
        current = row(channel, tick)
        expected.append(copy.deepcopy(current))
        prepared = encoder.prepare(current, wait=tick > 1)
        assert prepared.is_delta == (tick > 1)

        def mutate():
            record = record_of(channel, current)
            record["code_revision"]["metadata"]["branch"] = "mutated"
            record["target"]["route"].append("mutated")
            record["policy"]["name"] = "mutated"
            record["state"]["large"].append("mutated")
            record["evidence"]["changed_list"][0]["value"] = -1
            record["evidence"]["changed_list"].append({"value": -2})

        if mutation_time == "before_encoding":
            mutate()
        line = encode_line(prepared)
        if tick == 2:
            assert b'"changed_list":[{"value":2}]' in line
        if mutation_time == "before_commit":
            mutate()
        encoder.commit(prepared, len(line))
        lines.append(line)

    # A genuine scope change must create a fresh full anchor, then allow deltas.
    for tick in (4, 5):
        current = row(channel, tick, scope="new")
        expected.append(copy.deepcopy(current))
        prepared = encoder.prepare(current, wait=True)
        assert prepared.is_delta == (tick == 5)
        line = encode_line(prepared)
        encoder.commit(prepared, len(line))
        lines.append(line)

    raw = b"".join(lines)
    assert decode_jsonl(raw, channel) == expected
    assert list(iter_stream(BytesIO(raw), channel)) == expected
