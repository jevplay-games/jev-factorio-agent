import hashlib
import os

import pytest

from jev_factorio import acceptance_io


@pytest.mark.parametrize('reader', [acceptance_io.stable_read, acceptance_io.hash_file])
@pytest.mark.parametrize('change', ['same_content', 'different_content', 'missing', 'symlink', 'directory'])
def test_path_change_after_final_descriptor_sample_is_rejected(tmp_path, monkeypatch, reader, change):
    path = tmp_path / 'input'
    path.write_bytes(b'original')
    replacement = tmp_path / 'replacement'
    if change in ('same_content', 'different_content'):
        replacement.write_bytes(b'original' if change == 'same_content' else b'different')
    original_fstat = os.fstat
    calls = 0

    def switch_after_sample(fd):
        nonlocal calls
        result = original_fstat(fd)
        calls += 1
        if calls == 2:
            if change in ('same_content', 'different_content'):
                os.replace(replacement, path)
            else:
                path.unlink()
                if change == 'symlink':
                    path.symlink_to(tmp_path / 'absent')
                elif change == 'directory':
                    path.mkdir()
        return result

    monkeypatch.setattr(acceptance_io.os, 'fstat', switch_after_sample)
    with pytest.raises((ValueError, OSError)):
        reader(path)
    assert calls == 2


@pytest.mark.parametrize('reader', [acceptance_io.stable_read, acceptance_io.hash_file])
def test_stable_file_and_size_limits(tmp_path, reader):
    path = tmp_path / 'input'
    data = b'x' * (1024 * 1024 + 17)
    path.write_bytes(data)
    expected = data if reader is acceptance_io.stable_read else {
        'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)
    }
    assert reader(path, maximum=len(data)) == expected
    with pytest.raises(ValueError):
        reader(path, maximum=len(data) - 1)
    path.write_bytes(b'')
    if reader is acceptance_io.hash_file:
        with pytest.raises(ValueError):
            reader(path)
    else:
        assert reader(path) == b''


@pytest.mark.skipif(os.name != 'posix', reason='POSIX file permissions')
def test_private_mode_is_enforced(tmp_path):
    path = tmp_path / 'config'
    path.write_bytes(b'config')
    path.chmod(0o600)
    assert acceptance_io.stable_read(path, private=True) == b'config'
    path.chmod(0o644)
    with pytest.raises(ValueError, match='Private configuration'):
        acceptance_io.stable_read(path, private=True)
    assert acceptance_io.stable_read(path) == b'config'
