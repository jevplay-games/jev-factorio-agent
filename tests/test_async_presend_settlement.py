"""Pre-send settlement evidence must agree with the provider journal."""
import json

import pytest

from jev_factorio.async_decision_archive import AsyncDecisionArchive, AsyncDecisionArchiveError
from test_async_controller_checkpoint import _hash, _record


@pytest.fixture
def archived(tmp_path):
    archive = AsyncDecisionArchive(tmp_path / "archive")
    pointer = archive.store(_record())
    return archive, archive.load(pointer)


@pytest.mark.parametrize("state", ["consumed", "failed"])
def test_response_cannot_be_pre_send_cancellation(archived, state):
    archive, record = archived
    before = (archive.directory / (record["archive_id"] + ".json")).read_bytes()
    valid = archive.settlement_entry(
        record, disposition="cancelled", wal_state=state,
        wal_phase="response_received", wal_record_sha256="d" * 64,
    )
    bad = {**valid, "disposition": "cancelled_before_send"}
    with pytest.raises(AsyncDecisionArchiveError, match="settlement"):
        archive.settlement_entry(
            record, disposition="cancelled_before_send", wal_state=state,
            wal_phase="response_received", wal_record_sha256="d" * 64,
        )
    with pytest.raises(AsyncDecisionArchiveError, match="settlement"):
        archive.validate_settlement_entry(bad)
    with pytest.raises(AsyncDecisionArchiveError, match="settlement"):
        archive.store_settlement(record, bad)
    assert (archive.directory / (record["archive_id"] + ".json")).read_bytes() == before
    assert archive.load_settlement(record) is None


@pytest.mark.parametrize("state", ["consumed", "failed"])
def test_recomputed_contradictory_marker_is_rejected_without_mutation(archived, state):
    archive, record = archived
    entry = archive.settlement_entry(
        record, disposition="cancelled", wal_state=state,
        wal_phase="response_received", wal_record_sha256="d" * 64,
    )
    archive.store_settlement(record, entry)
    path = archive.directory / (record["archive_id"] + ".settled")
    entry["disposition"] = "cancelled_before_send"
    path.write_text(json.dumps({"schema": 1, **entry, "entry_sha256": _hash(entry)}))
    before = path.read_bytes()
    record_path = archive.directory / (record["archive_id"] + ".json")
    record_before = record_path.read_bytes()
    with pytest.raises(AsyncDecisionArchiveError, match="settlement"):
        AsyncDecisionArchive(archive.directory).load_settlement(record)
    assert path.read_bytes() == before
    assert record_path.read_bytes() == record_before


@pytest.mark.parametrize("disposition,state,phase", [
    ("cancelled_before_send", None, None),
    ("cancelled_before_send", "failed", "not_sent"),
    ("cancelled", "consumed", "response_received"),
    ("cancelled", "failed", "response_received"),
])
def test_valid_cancellation_markers_round_trip(archived, disposition, state, phase):
    archive, record = archived
    entry = archive.settlement_entry(
        record, disposition=disposition, wal_state=state, wal_phase=phase,
        wal_record_sha256="d" * 64 if state else None,
    )
    assert archive.validate_settlement_entry(entry) == entry
    archive.store_settlement(record, entry)
    assert AsyncDecisionArchive(archive.directory).load_settlement(record) == entry
