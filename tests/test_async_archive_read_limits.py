"""Bounds and nonblocking reads for retained async archive evidence."""
import os
import ntpath
from pathlib import Path
import subprocess
import sys

import pytest

import jev_factorio.async_decision_archive as archive_module
from jev_factorio.async_decision_archive import (
    AsyncDecisionArchive, AsyncDecisionArchiveBusy, AsyncDecisionArchiveError,
)
from test_async_controller_checkpoint import _record


def test_records_rejects_mixed_case_extension_with_windows_matching(tmp_path, monkeypatch):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    (archive.directory / f'{"a" * 64}.JSON').write_text("evidence")
    monkeypatch.setattr(archive_module.os.path, "normcase", ntpath.normcase)
    with pytest.raises(AsyncDecisionArchiveError, match="unsafe record name"):
        archive.records()


@pytest.mark.skipif(os.name != "nt", reason="requires a Windows filesystem")
def test_records_rejects_case_only_extension_rename_on_windows(tmp_path):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    record = _record()
    archive.store(record)
    path = archive.directory / f'{record["archive_id"]}.json'
    temporary = archive.directory / "rename.tmp"
    path.rename(temporary)
    temporary.rename(path.with_suffix(".JSON"))
    assert path.exists()
    with pytest.raises(AsyncDecisionArchiveError, match="unsafe record name"):
        archive.records()


def test_records_stops_enumerating_after_limit(tmp_path, monkeypatch):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    monkeypatch.setattr(archive_module, "MAX_ARCHIVE_RECORDS", 2)
    for index in range(20):
        (archive.directory / f"{index:064x}.json").write_text("evidence")
    original_scandir = os.scandir
    consumed = []

    class CountingIterator:
        def __init__(self, path):
            self.iterator = original_scandir(path)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.iterator.close()

        def __iter__(self):
            return self

        def __next__(self):
            entry = next(self.iterator)
            if entry.name.endswith(".json"):
                consumed.append(entry.name)
                assert len(consumed) <= 3, "enumerated past the first excess record"
            return entry

    monkeypatch.setattr(archive_module.os, "scandir", CountingIterator)
    with pytest.raises(AsyncDecisionArchiveError, match="record bound"):
        archive.records()
    assert len(consumed) == 3
    assert all((archive.directory / name).read_text() == "evidence" for name in consumed)


def test_at_limit_order_reopen_and_idempotent_store(tmp_path, monkeypatch):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    monkeypatch.setattr(archive_module, "MAX_ARCHIVE_RECORDS", 2)
    record = _record()
    pointer = archive.store(record)
    second = _record()
    second["archive_id"] = "0" * 64
    second_pointer = archive.store(second)
    path = archive.directory / f'{record["archive_id"]}.json'
    original = path.read_bytes()
    assert archive.store(record) == pointer
    reopened = AsyncDecisionArchive(archive.directory)
    records = reopened.records()
    assert [item["archive_id"] for item in records] == [second["archive_id"], record["archive_id"]]
    assert reopened.load(pointer) == records[1]
    assert reopened.load(second_pointer) == records[0]
    entry = archive.settlement_entry(records[1], disposition="no_action", wal_state=None,
                                     wal_phase=None, wal_record_sha256=None)
    archive.store_settlement(records[1], entry)
    assert reopened.load_settlement(records[1]) == entry
    third = _record()
    third["archive_id"] = "1" * 64
    with pytest.raises(AsyncDecisionArchiveBusy):
        archive.store(third)
    assert not (archive.directory / f'{third["archive_id"]}.json').exists()
    assert path.read_bytes() == original
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


@pytest.mark.skipif(os.name != "posix", reason="named pipes require POSIX")
@pytest.mark.parametrize("operation", ["load", "store", "records", "load_settlement", "store_settlement"])
def test_named_pipe_is_rejected_without_blocking_or_losing_evidence(tmp_path, operation):
    script = r'''
import os, sys
from pathlib import Path
from jev_factorio.async_decision_archive import AsyncDecisionArchive, AsyncDecisionArchiveError
from test_async_controller_checkpoint import _record

archive = AsyncDecisionArchive(Path(sys.argv[1]))
record = _record()
pointer = archive.store(record)
sealed = archive.load(pointer)
entry = archive.settlement_entry(sealed, disposition="no_action", wal_state=None,
                                 wal_phase=None, wal_record_sha256=None)
record_path = archive.directory / (record["archive_id"] + ".json")
settlement_path = archive.directory / (record["archive_id"] + ".settled")
operation = sys.argv[2]
if "settlement" in operation:
    evidence = record_path.read_bytes()
    os.mkfifo(settlement_path, 0o600)
    pipe = settlement_path
else:
    evidence = record_path.read_bytes()
    backup = archive.directory / "retained-evidence"
    record_path.rename(backup)
    os.mkfifo(record_path, 0o600)
    pipe = record_path
try:
    if operation == "load": archive.load(pointer)
    elif operation == "store": archive.store(record)
    elif operation == "records": archive.records()
    elif operation == "load_settlement": archive.load_settlement(sealed)
    else: archive.store_settlement(sealed, entry)
except AsyncDecisionArchiveError:
    pass
else:
    raise AssertionError("FIFO accepted")
assert pipe.exists() and not pipe.is_file()
assert (record_path if "settlement" in operation else backup).read_bytes() == evidence
'''
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).parent), env.get("PYTHONPATH", "")])
    subprocess.run([sys.executable, "-c", script, str(tmp_path / "archive"), operation],
                   env=env, check=True, timeout=5, capture_output=True, text=True)
