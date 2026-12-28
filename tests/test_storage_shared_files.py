"""Cross-root attribution remains conservative without changing the files."""
from jev_factorio.storage_audit import growth, snapshot


def roots(tmp_path):
    result = {name: tmp_path / name for name in ("gameplay", "dashboard", "independent")}
    for path in result.values():
        path.mkdir()
    return result


def compare(before, after):
    after["at"] = before["at"] + 10
    return growth(before, after)["roots"]


def test_added_and_removed_cross_root_link(tmp_path):
    paths = roots(tmp_path)
    source = paths["gameplay"] / "payload"
    source.write_bytes(b"x" * 8192)
    independent = paths["independent"] / "file"
    independent.write_bytes(b"independent")
    initial = snapshot(paths)
    alias = paths["dashboard"] / "alias"
    alias.hardlink_to(source)
    shared = snapshot(paths)
    assert sum(row["logical_bytes"] for row in shared["roots"].values()) == 8192 + len(b"independent")
    alias.unlink()
    removed = snapshot(paths)
    for result in (compare(initial, shared), compare(shared, removed)):
        for name in ("gameplay", "dashboard"):
            assert not result[name]["comparable"]
            assert result[name]["allocated_delta"] is None
            assert result[name]["bytes_per_second"] is None
        assert result["independent"]["allocated_delta"] == 0
        assert result["independent"]["bytes_per_second"] == 0
    assert source.read_bytes() == b"x" * 8192
    assert independent.read_bytes() == b"independent"


def test_links_within_one_root_do_not_suppress_growth(tmp_path):
    paths = roots(tmp_path)
    source = paths["gameplay"] / "payload"
    source.write_bytes(b"a" * 8192)
    (paths["gameplay"] / "alias").hardlink_to(source)
    before = snapshot(paths)
    source.write_bytes(b"b" * 16384)
    after = snapshot(paths)
    assert before["roots"]["gameplay"]["logical_bytes"] == 8192
    result = compare(before, after)
    assert result["gameplay"]["comparable"]
    assert result["gameplay"]["allocated_delta"] > 0


def test_partial_scan_cannot_hide_cross_root_sharing(tmp_path):
    paths = roots(tmp_path)
    source = paths["dashboard"] / "payload"
    source.write_bytes(b"x" * 8192)
    (paths["gameplay"] / "alias").hardlink_to(source)
    partial = snapshot(paths, maximum_entries=1)
    complete = snapshot(paths)
    assert not partial["complete"]
    result = compare(partial, complete)
    assert not result["dashboard"]["comparable"]
    assert not result["gameplay"]["comparable"]
    assert result["dashboard"]["allocated_delta"] is None


def test_historical_reports_are_readable_but_sharing_is_unknown(tmp_path):
    paths = roots(tmp_path)
    (paths["gameplay"] / "payload").write_bytes(b"x")
    old = snapshot(paths)
    for row in old["roots"].values():
        row.pop("shared_roots", None)
    new = snapshot(paths)
    result = compare(old, new)
    assert all(not row["comparable"] for row in result.values())
    single_old = {**old, "roots": {"gameplay": old["roots"]["gameplay"]}}
    single_new = {**new, "roots": {"gameplay": new["roots"]["gameplay"]}}
    assert compare(single_old, single_new)["gameplay"]["allocated_delta"] == 0
