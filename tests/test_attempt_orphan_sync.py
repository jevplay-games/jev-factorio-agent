from copy import deepcopy
import hashlib
import os
import stat

import pytest

from jev_factorio import blocked_persistence
from jev_factorio import blocked_recovery_archive as archive
from jev_factorio.memory import CampaignMemory
from test_blocked_recovery_archive import (
    SESSION, SOURCE, TARGET, _allow_storage, _encode, _fill_tail, _full_memory,
)


def _old_checkpoint(tmp_path, monkeypatch):
    _allow_storage(monkeypatch)
    checkpoint = tmp_path / 'campaign.json'
    memory = _full_memory()
    index = archive.archive_full_tail(checkpoint, memory)
    index.close()
    _fill_tail(memory, 1024, 1024)
    checkpoint.write_bytes(_encode(memory))
    return checkpoint, memory


def _fail_first_file_sync(monkeypatch):
    real_fsync = os.fsync
    failed = []

    def fail(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode) and not failed:
            failed.append(True)
            raise OSError('injected file sync failure')
        return real_fsync(fd)

    monkeypatch.setattr(archive.os, 'fsync', fail)
    return real_fsync


def test_complete_orphan_retry_syncs_before_publication_and_reload(tmp_path, monkeypatch):
    checkpoint, memory = _old_checkpoint(tmp_path, monkeypatch)
    prior = deepcopy(memory.blocked_recovery_archive)
    history = deepcopy(memory.blocked_recovery['attempts'])
    original = checkpoint.read_bytes()
    real_fsync = _fail_first_file_sync(monkeypatch)
    with pytest.raises(OSError, match='injected file sync'):
        archive.archive_full_tail(checkpoint, memory)
    assert memory.blocked_recovery_archive == prior
    assert memory.blocked_recovery['attempts'] == history
    assert checkpoint.read_bytes() == original
    segments = list(archive._directory(checkpoint).glob('segment-*.json'))
    assert len(segments) == 2

    restored = CampaignMemory.load(checkpoint, SESSION, TARGET)
    restored._blocked_recovery_archive_index.close()
    events = []
    real_dir_sync = archive._sync_directory
    real_open = os.open
    opened = {}
    segment_modes = []
    segment_flags = []

    def tracked_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        opened[fd] = flags
        if os.path.basename(path).startswith('segment-'):
            segment_modes.append(flags & (os.O_WRONLY | os.O_RDWR))
            segment_flags.append(flags)
        return fd

    def fsync(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            if opened[fd] & (os.O_WRONLY | os.O_RDWR) != os.O_RDWR:
                raise OSError('file sync requires write access')
            assert restored.blocked_recovery_archive == prior
            assert restored.blocked_recovery['attempts'] == history
            events.append('file')
        return real_fsync(fd)

    def sync_dir(path):
        if path == archive._directory(checkpoint):
            assert restored.blocked_recovery_archive == prior
            assert restored.blocked_recovery['attempts'] == history
            events.append('directory')
        return real_dir_sync(path)

    monkeypatch.setattr(archive.os, 'open', tracked_open)
    monkeypatch.setattr(archive.os, 'fsync', fsync)
    monkeypatch.setattr(archive, '_sync_directory', sync_dir)
    index = archive.archive_full_tail(checkpoint, restored)
    try:
        assert events == ['file', 'directory']
        assert os.O_RDONLY in segment_modes
        assert os.O_RDWR in segment_modes
        if hasattr(os, 'O_NONBLOCK'):
            assert all(flags & os.O_NONBLOCK for flags in segment_flags)
        assert restored.blocked_recovery_archive['entry_count'] == 2048
        assert restored.blocked_recovery['attempts'] == []
        monkeypatch.setattr(archive.os, 'fsync', real_fsync)
        monkeypatch.setattr(archive, '_sync_directory', real_dir_sync)
        restored.save(checkpoint)
    finally:
        index.close()
    reloaded = CampaignMemory.load(checkpoint, SESSION, TARGET)
    try:
        digest = hashlib.sha256(b'decision-1500').hexdigest()
        assert blocked_persistence.was_attempted(
            reloaded, SOURCE, digest, archive_index=reloaded._blocked_recovery_archive_index)
        with pytest.raises(ValueError, match='already attempted'):
            blocked_persistence.record_attempt(reloaded, SOURCE, digest, 'low choice confidence', 2048,
                                               archive_index=reloaded._blocked_recovery_archive_index)
    finally:
        reloaded._blocked_recovery_archive_index.close()


def test_second_sync_failure_preserves_pointer_and_tail(tmp_path, monkeypatch):
    checkpoint, memory = _old_checkpoint(tmp_path, monkeypatch)
    old = checkpoint.read_bytes()
    prior = deepcopy(memory.blocked_recovery_archive)
    history = deepcopy(memory.blocked_recovery['attempts'])
    _fail_first_file_sync(monkeypatch)
    with pytest.raises(OSError, match='injected file sync'):
        archive.archive_full_tail(checkpoint, memory)
    resumed = CampaignMemory.load(checkpoint, SESSION, TARGET)
    resumed._blocked_recovery_archive_index.close()
    _fail_first_file_sync(monkeypatch)
    with pytest.raises(OSError, match='injected file sync'):
        archive.archive_full_tail(checkpoint, resumed)
    assert resumed.blocked_recovery_archive == prior
    assert resumed.blocked_recovery['attempts'] == history
    assert checkpoint.read_bytes() == old


@pytest.mark.parametrize('mutation', ['replace', 'edit', 'chmod'])
def test_orphan_changed_during_sync_is_rejected(tmp_path, monkeypatch, mutation):
    checkpoint, memory = _old_checkpoint(tmp_path, monkeypatch)
    prior = deepcopy(memory.blocked_recovery_archive)
    history = deepcopy(memory.blocked_recovery['attempts'])
    real_fsync = _fail_first_file_sync(monkeypatch)
    with pytest.raises(OSError, match='injected file sync'):
        archive.archive_full_tail(checkpoint, memory)
    directory = archive._directory(checkpoint)
    orphan = next(p for p in directory.glob('segment-*.json') if prior['head_sha256'] not in p.name)
    synced = []
    def mutate(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode) and not synced:
            synced.append(True)
            if mutation == 'replace':
                replacement = orphan.with_suffix('.tmp')
                replacement.write_bytes(orphan.read_bytes())
                replacement.chmod(0o600)
                replacement.replace(orphan)
            elif mutation == 'edit':
                with orphan.open('r+b') as out:
                    out.write(b'!')
            else:
                orphan.chmod(0o400)
        return real_fsync(fd)
    monkeypatch.setattr(archive.os, 'fsync', mutate)
    with pytest.raises((OSError, ValueError)):
        archive.archive_full_tail(checkpoint, memory)
    assert synced
    assert memory.blocked_recovery_archive == prior
    assert memory.blocked_recovery['attempts'] == history


def test_partial_orphan_is_not_overwritten(tmp_path, monkeypatch):
    checkpoint, memory = _old_checkpoint(tmp_path, monkeypatch)
    prior = deepcopy(memory.blocked_recovery_archive)
    history = deepcopy(memory.blocked_recovery['attempts'])
    _fail_first_file_sync(monkeypatch)
    with pytest.raises(OSError, match='injected file sync'):
        archive.archive_full_tail(checkpoint, memory)
    directory = archive._directory(checkpoint)
    orphan = next(p for p in directory.glob('segment-*.json') if prior['head_sha256'] not in p.name)
    partial = orphan.read_bytes()[:20]
    orphan.write_bytes(partial)
    with pytest.raises(ValueError, match='does not match exact history'):
        archive.archive_full_tail(checkpoint, memory)
    assert orphan.read_bytes() == partial
    assert memory.blocked_recovery_archive == prior
    assert memory.blocked_recovery['attempts'] == history
