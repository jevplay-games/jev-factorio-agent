"""Growth evidence validates snapshots without modifying inventory roots."""
from copy import deepcopy

import pytest

from jev_factorio.storage_audit import growth, snapshot


@pytest.fixture
def samples(tmp_path):
    roots = {name: tmp_path / name for name in ("controller", "other")}
    for root in roots.values():
        root.mkdir()
        (root / "data").write_bytes(b'a' * 8192)
    before = snapshot(roots)
    (roots["controller"] / "data").write_bytes(b'b' * 16384)
    after = snapshot(roots)
    after["at"] = before["at"] + 10
    return roots, before, after


def test_normal_and_negative_growth_is_allocated_not_logical(samples):
    roots, before, after = samples
    report = growth(before, after)
    for name in roots:
        old, new = before["roots"][name], after["roots"][name]
        row = report["roots"][name]
        assert row["allocated_delta"] == new["allocated_bytes"] - old["allocated_bytes"]
        assert row["bytes_per_second"] == row["allocated_delta"] / 10
    reverse = deepcopy(after)
    reverse["at"] = after["at"] + 10
    reverse["roots"]["controller"]["allocated_bytes"] = 0
    reverse["roots"]["controller"]["logical_bytes"] = 100000
    assert growth(after, reverse)["roots"]["controller"]["allocated_delta"] < 0
    assert (roots["controller"] / "data").read_bytes() == b'b' * 16384


def test_incomplete_and_changed_identity_are_incomparable(samples):
    _, before, after = samples
    for field, value in (("complete", False), ("device", after["roots"]["controller"]["device"] + 1), ("path", "/different")):
        changed = deepcopy(after)
        changed["roots"]["controller"][field] = value
        if field == "complete":
            changed["complete"] = False
        row = growth(before, changed)["roots"]["controller"]
        assert row == {"comparable": False, "allocated_delta": None, "bytes_per_second": None}
        assert growth(before, changed)["roots"]["other"]["comparable"]


def test_real_partial_scan_is_incomparable(samples):
    roots, before, after = samples
    partial = snapshot(roots, maximum_entries=1)
    partial["at"] = before["at"] + 5
    assert not partial["complete"]
    assert any(not row["comparable"] for row in growth(before, partial)["roots"].values())


@pytest.mark.parametrize("field,value", [
    ("schema", True), ("schema", 2), ("at", True), ("at", float('nan')),
    ("at", float('inf')), ("complete", 1), ("roots", []), ("roots", {}),
])
def test_invalid_snapshot_rejected(samples, field, value):
    _, before, after = samples
    after[field] = value
    with pytest.raises(ValueError):
        growth(before, after)


@pytest.mark.parametrize("field,value", [
    ("complete", "yes"), ("complete", 1), ("errors", True), ("errors", -1),
    ("errors", 1), ("entries", False), ("cross_filesystem_skips", -1),
    ("device", True), ("device", -1), ("path", ""), ("path", None),
    ("allocated_bytes", True), ("allocated_bytes", -1), ("allocated_bytes", 1.5),
    ("logical_bytes", False), ("logical_bytes", -1), ("logical_bytes", float('nan')),
])
def test_invalid_row_rejected(samples, field, value):
    _, before, after = samples
    after["roots"]["controller"][field] = value
    with pytest.raises(ValueError):
        growth(before, after)


def test_bad_shapes_and_times_rejected(samples):
    _, before, after = samples
    cases = [None, [], {}, {**after, "roots": {"controller": None}},
             {**after, "at": before["at"]}, {**after, "at": before["at"] - 1},
             {**after, "roots": {"controller": after["roots"]["controller"]}}]
    for invalid in cases:
        with pytest.raises(ValueError):
            growth(before, invalid)
    first, second = deepcopy(before), deepcopy(after)
    first["at"], second["at"] = -1e308, 1e308
    with pytest.raises(ValueError):
        growth(first, second)


def test_incomplete_scan_with_errors_is_valid_but_incomparable(samples):
    _, before, after = samples
    before["complete"] = False
    before["roots"]["controller"]["complete"] = False
    before["roots"]["controller"]["errors"] = 1
    assert growth(before, after)["roots"]["controller"]["allocated_delta"] is None


def test_missing_fields_and_both_inputs_are_validated(samples):
    _, before, after = samples
    for side in (0, 1):
        for field in ("path", "device", "complete", "errors", "allocated_bytes", "logical_bytes"):
            pair = [deepcopy(before), deepcopy(after)]
            del pair[side]["roots"]["controller"][field]
            with pytest.raises(ValueError):
                growth(*pair)


def test_rate_overflow_is_rejected(samples):
    _, before, after = samples
    before["at"], after["at"] = 0, 1e-320
    after["roots"]["controller"]["allocated_bytes"] = 10**400
    with pytest.raises(ValueError):
        growth(before, after)
