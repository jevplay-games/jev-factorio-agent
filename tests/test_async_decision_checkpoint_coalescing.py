"""Async archive ownership must participate in checkpoint coalescing."""
import json

import pytest

import jev_factorio.checkpoint_io as checkpoint_io
from jev_factorio.async_decision_archive import AsyncDecisionArchive
from jev_factorio.memory import CampaignMemory
from test_async_controller_checkpoint import _hash, _record


def _assert_saved_twice(memory, path, pointer, history):
    memory.save(path)
    metrics = memory._checkpoint_metrics
    assert metrics['status'] == 'written'
    assert metrics['capture_calls'] == metrics['serialization_calls'] == 1
    assert metrics['file_sync_calls'] == 1
    assert metrics['verification_read_calls'] == 1
    if checkpoint_io.os.name == 'posix':
        assert metrics['directory_sync_calls'] == 1
    installed = path.read_bytes()
    data = json.loads(installed)
    assert data.get('async_decision') == pointer
    assert ('async_decision' in data) == (pointer is not None)
    assert data['history'] == history
    restored = CampaignMemory.load(path, 'session-a', 'rocket_launch')
    assert restored.async_decision == pointer
    assert restored.history == history

    memory.save(path)
    metrics = memory._checkpoint_metrics
    assert metrics['status'] == 'unchanged'
    assert metrics['capture_calls'] == metrics['serialization_calls'] == 0
    assert metrics['file_sync_calls'] == metrics['directory_sync_calls'] == 0
    assert metrics['verification_read_calls'] == 0
    assert path.read_bytes() == installed
    restored = CampaignMemory.load(path, 'session-a', 'rocket_launch')
    assert restored.async_decision == pointer
    assert restored.history == history


@pytest.mark.parametrize('disposition', ['selected', 'no_action'])
def test_archive_transitions_are_written_and_exact_repeats_coalesce(tmp_path, disposition):
    archive = AsyncDecisionArchive(tmp_path / 'archives')
    first = archive.store(_record())
    other_record = _record('cccccccc-cccc-4ccc-8ccc-cccccccccccc')
    other_record['archive_id'] = 'b' * 64
    second = archive.store(other_record)
    memory = CampaignMemory('session-a', 'rocket_launch')
    path = tmp_path / 'campaign.json'

    entries = []
    history = []
    for pointer, current_disposition in [(first, 'no_action'), (second, disposition)]:
        current_record = archive.load(pointer)
        memory.async_decision = pointer
        _assert_saved_twice(memory, path, pointer, history)

        selected = current_disposition == 'selected'
        plan_id = 'plan-a' if selected else None
        plan_hash = 'e' * 64 if selected else None
        settled = archive.pointer(current_record, current_disposition, plan_id, plan_hash)
        memory.async_decision = settled
        _assert_saved_twice(memory, path, settled, history)

        entry = archive.settlement_entry(
            current_record, disposition=current_disposition,
            wal_state='consumed' if selected else 'failed',
            wal_phase='response_received', wal_record_sha256='d' * 64,
            selected_plan_id=plan_id, selected_plan_sha256=plan_hash,
        )
        entries = [*entries, entry]
        memory.event('async_decision_settled', schema=1, entries=entries,
                     entries_sha256=_hash(entries))
        history = [{'kind': 'async_decision_settled', 'schema': 1,
                    'entries': entries, 'entries_sha256': _hash(entries)}]
        # The controller installs settlement history and clears the pointer
        # together before writing the archive's settlement marker.
        memory.async_decision = None
        _assert_saved_twice(memory, path, None, history)



def test_failed_changed_pointer_replacement_cannot_be_a_cache_hit(tmp_path, monkeypatch):
    archive = AsyncDecisionArchive(tmp_path / 'archives')
    pending = archive.store(_record())
    record = archive.load(pending)
    settled = archive.pointer(record, 'no_action')
    memory = CampaignMemory('session-a', 'rocket_launch')
    path = tmp_path / 'campaign.json'
    memory.async_decision = pending
    _assert_saved_twice(memory, path, pending, [])
    old_bytes = path.read_bytes()
    memory.async_decision = settled

    def fail_replace(source, destination):
        raise OSError('injected replacement failure')

    with monkeypatch.context() as patch:
        patch.setattr(checkpoint_io.os, 'replace', fail_replace)
        with pytest.raises(OSError, match='injected replacement failure'):
            memory.save(path)
    metrics = memory._checkpoint_metrics
    assert metrics['status'] == 'failed'
    assert metrics['capture_calls'] == metrics['serialization_calls'] == 1
    assert metrics['file_sync_calls'] == 1
    assert memory._checkpoint_cache is None
    assert path.read_bytes() == old_bytes
    assert json.loads(old_bytes)['async_decision'] == pending
    assert CampaignMemory.load(path, 'session-a', 'rocket_launch').async_decision == pending

    _assert_saved_twice(memory, path, settled, [])
