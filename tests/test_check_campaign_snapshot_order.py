"""Campaign reports bind each observation to its record and ordered epoch."""
from copy import deepcopy
import hashlib
import json

import pytest

from jev_factorio.campaign_report import analyze
from jev_factorio.state import GameSnapshot


def rows():
    result = []
    for i, (start, end) in enumerate(((10, 15), (15, 15), (20, 25))):
        before = GameSnapshot(tick=start, session_id="session", world_kind="fle").for_jev()
        after = deepcopy(before)
        after["tick"] = end
        for state in (before, after):
            state["factory"] = {"produced": {"iron": i},
                                "consumed": {"automation-science-pack": i},
                                "acceptance_runtime": {"speed": 1, "tick_paused": False,
                                                       "session_id": "session"}}
        result.append({"session_id": "session", "world_kind": "fle", "process_id": "proc",
                       "code_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
                       "campaign_treatment": {"schema": 1, "lead_time_supply": False,
                           "coverage_margin_lookahead": False, "profile_observations": False,
                           "consolidated_observations": False},
                       "recorded_at_utc": f"2026-01-01T00:{i * 15:02}:00+00:00",
                       "tick": start, "state": before, "after_state": after})
    return result


def report(tmp_path, data):
    path = tmp_path / "capture.jsonl"
    raw = b"".join((json.dumps(row) + "\n").encode() for row in data)
    path.write_bytes(raw)
    return analyze(path), hashlib.sha256(raw).hexdigest()


def test_advancing_action_and_equal_tick_wait(tmp_path):
    result, digest = report(tmp_path, rows())
    assert result["measurement_eligible"]
    assert result["capture_sha256"] == digest
    assert result["science_consumed_per_decision"] == 1
    assert result["science_consumed_per_actor_minute"] == pytest.approx(2 / 30)
    assert not result["native_acceptance_proven"] and not result["deployment_authorized"]


@pytest.mark.parametrize("change", ["middle_start", "middle_end", "session_before", "session_after",
                                    "world_before", "world_after", "top_tick"])
def test_rejects_corrupt_middle_observation(tmp_path, change):
    data = rows()
    middle = data[1]
    if change == "middle_start":
        middle["tick"] = middle["state"]["tick"] = 14
        middle["after_state"]["tick"] = 16
    elif change == "middle_end":
        middle["tick"] = middle["state"]["tick"] = 17
        middle["after_state"]["tick"] = 16
    elif change == "top_tick":
        middle["tick"] = 16
    else:
        field, which = change.split("_")
        middle["state" if which == "before" else "after_state"][
            "session_id" if field == "session" else "world_kind"] = "other"
    with pytest.raises(ValueError):
        report(tmp_path, data)


@pytest.mark.parametrize("field", ["state", "after_state"])
@pytest.mark.parametrize("value", [None, {}, False, [], "", 0, {"tick": True}, {"tick": -1}])
def test_present_malformed_snapshot_rejected(tmp_path, field, value):
    data = rows()
    data[1][field] = value
    with pytest.raises(ValueError):
        report(tmp_path, data)


@pytest.mark.parametrize("field", ["session_id", "world_kind"])
@pytest.mark.parametrize("value", [None, "", False, 1])
def test_present_malformed_snapshot_identity_rejected(tmp_path, field, value):
    data = rows()
    data[1]["after_state"][field] = value
    with pytest.raises(ValueError):
        report(tmp_path, data)


@pytest.mark.parametrize("value", [None, True, -1, "15"])
def test_invalid_record_tick_rejected(tmp_path, value):
    data = rows()
    data[1]["tick"] = value
    with pytest.raises(ValueError):
        report(tmp_path, data)


def test_missing_both_snapshots_rejected(tmp_path):
    data = rows()
    del data[1]["state"]
    del data[1]["after_state"]
    with pytest.raises(ValueError):
        report(tmp_path, data)


@pytest.mark.parametrize("survivor", ["state", "after_state"])
def test_legacy_single_snapshot_and_missing_snapshot_identity(tmp_path, survivor):
    data = rows()
    for row in data:
        row.pop("after_state" if survivor == "state" else "state")
        row[survivor].pop("session_id")
        row[survivor].pop("world_kind")
        if survivor == "after_state":
            row.pop("tick")
    result, _ = report(tmp_path, data)
    assert result["records"] == 3
