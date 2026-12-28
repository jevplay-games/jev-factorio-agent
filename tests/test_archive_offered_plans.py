"""Offered plans must be exact typed rows from the archived candidates."""
from copy import deepcopy
import json

import pytest

from jev_factorio.async_decision_archive import AsyncDecisionArchive, AsyncDecisionArchiveError
from jev_factorio.skills import Plan, Step
from test_async_controller_checkpoint import _hash, _record


def _plans():
    plans = [
        Plan(name, "stockpile_fuel", "Gather coal", (
            Step("mine_coal", "inventory", "coal", threshold=5),
        ), materials={"evidence": {"available": 1, "verified": True}})
        for name in ("first", "second", "third")
    ]
    # The controller converts Plan.to_dict() tuples to JSON lists before store.
    return json.loads(json.dumps([plan.to_dict() for plan in plans]))


def _valid_record():
    record = _record()
    candidates = _plans()
    record["selector"]["candidate_plans"] = candidates
    record["selector"]["offered_plans"] = deepcopy([candidates[2], candidates[0]])
    return record


def _mutate(record, case):
    selector = record["selector"]
    candidates = selector["candidate_plans"]
    offered = selector["offered_plans"]
    if case == "step":
        offered[0]["steps"][0]["action"] = "idle"
    elif case == "material":
        offered[0]["materials"]["evidence"]["available"] = 2
    elif case == "integer_float":
        offered[0]["steps"][0]["threshold"] = 5.0
    elif case == "integer_bool":
        offered[0]["materials"]["evidence"]["available"] = True
    elif case == "missing_candidate_id":
        del candidates[0]["id"]
    elif case == "missing_offered_id":
        del offered[0]["id"]
    elif case == "unknown_id":
        offered[0]["id"] = "unknown"
    elif case == "empty_id":
        offered[0]["id"] = ""
    elif case == "candidate_list_id":
        candidates[0]["id"] = []
    elif case == "offered_dict_id":
        offered[0]["id"] = {}
    elif case == "duplicate_candidate":
        candidates.append(deepcopy(candidates[0]))
    elif case == "duplicate_offer":
        offered.append(deepcopy(offered[0]))
    elif case == "empty_candidates":
        candidates.clear()
    elif case == "empty_offers":
        offered.clear()


CASES = ["step", "material", "integer_float", "integer_bool", "missing_candidate_id",
         "missing_offered_id", "unknown_id", "empty_id", "candidate_list_id",
         "offered_dict_id", "duplicate_candidate", "duplicate_offer", "empty_candidates",
         "empty_offers"]


def test_valid_subset_roundtrips_in_recorded_order(tmp_path):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    record = _valid_record()
    pointer = archive.store(record)
    loaded = AsyncDecisionArchive(archive.directory).load(pointer)
    assert loaded["selector"]["candidate_plans"] == record["selector"]["candidate_plans"]
    assert loaded["selector"]["offered_plans"] == record["selector"]["offered_plans"]
    assert [row["id"] for row in loaded["selector"]["offered_plans"]] == ["third", "first"]


@pytest.mark.parametrize("case", CASES)
def test_invalid_binding_rejected_before_publication_and_on_reopening(tmp_path, case):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    valid = _valid_record()
    invalid = deepcopy(valid)
    _mutate(invalid, case)
    with pytest.raises(AsyncDecisionArchiveError):
        archive.store(invalid)
    assert list(archive.directory.glob("*.json")) == []

    pointer = archive.store(valid)
    path = archive.directory / (valid["archive_id"] + ".json")
    original = path.read_bytes()
    with pytest.raises(AsyncDecisionArchiveError):
        archive.store(invalid)
    assert path.read_bytes() == original
    assert AsyncDecisionArchive(archive.directory).load(pointer)["selector"] == valid["selector"]

    # Simulate a self-consistent tampered record and pointer, bypassing only storage.
    sealed = {**invalid, "record_sha256": _hash(invalid)}
    path.write_text(json.dumps(sealed), encoding="utf-8")
    pointer["archive_sha256"] = sealed["record_sha256"]
    tampered = path.read_bytes()
    with pytest.raises(AsyncDecisionArchiveError):
        AsyncDecisionArchive(archive.directory).load(pointer)
    with pytest.raises(AsyncDecisionArchiveError):
        archive.store(valid)
    assert path.read_bytes() == tampered
