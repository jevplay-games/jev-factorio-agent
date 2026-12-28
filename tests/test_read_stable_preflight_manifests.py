"""Exercise the manifest CLI at the filesystem input boundary."""
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import sys

import pytest

from jev_factorio.native_acceptance_preflight import MAX_MANIFEST
from test_native_acceptance_preflight import manifest
from test_native_acceptance_window_v2 import isolated


ERROR = 'Cannot preflight an incomplete or invalid acceptance manifest.\n'
SECRET = 'manifest-private-sentinel'


def run_cli(path, env=None):
    return subprocess.run(
        [sys.executable, '-m', 'jev_factorio.native_acceptance_preflight', str(path)],
        capture_output=True, text=True, timeout=5, env=env,
    )


def assert_invalid(result):
    assert result.returncode == 2
    assert result.stdout == ''
    assert result.stderr == ERROR
    assert SECRET not in result.stdout + result.stderr


def make_manifest(kind):
    data = isolated() if kind == 'isolated' else manifest()
    if kind == 'timed':
        cutoff = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        data['original_cutoff_utc'] = data['runtime_cutoff_utc'] = cutoff
    data['private_notes'] = SECRET
    return json.dumps(data).encode()


@pytest.mark.parametrize('kind', ['timed', 'isolated'])
@pytest.mark.parametrize('extra', [0, 1])
def test_regular_manifest_size_boundary(kind, extra, tmp_path):
    path = tmp_path / 'manifest.json'
    content = make_manifest(kind)
    raw = content + b' ' * (MAX_MANIFEST + extra - len(content))
    path.write_bytes(raw)
    before = path.stat()
    result = run_cli(path)
    if extra:
        assert_invalid(result)
    else:
        assert result.returncode == 0 and result.stderr == ''
        report = json.loads(result.stdout)
        assert report['ready_for_operator_review']
        assert report['schema'] == (1 if kind == 'timed' else 2)
        assert not report['deployment_authorized'] and not report['native_acceptance_proven']
        assert SECRET not in result.stdout
    assert path.read_bytes() == raw
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_directory_is_rejected(tmp_path):
    path = tmp_path / 'directory'
    path.mkdir()
    child = path / 'evidence'
    child.write_text(SECRET)
    before = path.stat()
    assert_invalid(run_cli(path))
    assert child.read_text() == SECRET
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


@pytest.mark.skipif(not hasattr(os, 'symlink'), reason='symlinks unavailable')
def test_symlink_is_rejected_without_changing_target(tmp_path):
    target = tmp_path / 'target'
    raw = make_manifest('isolated')
    target.write_bytes(raw)
    path = tmp_path / 'link'
    path.symlink_to(target)
    before = path.lstat()
    assert_invalid(run_cli(path))
    assert path.is_symlink() and path.readlink() == target
    assert path.lstat().st_ino == before.st_ino
    assert target.read_bytes() == raw


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='FIFOs unavailable')
def test_writerless_fifo_is_rejected_without_blocking(tmp_path):
    path = tmp_path / 'fifo'
    os.mkfifo(path)
    before = path.lstat()
    assert_invalid(run_cli(path))
    after = path.lstat()
    assert (after.st_ino, after.st_mode, after.st_mtime_ns) == (before.st_ino, before.st_mode, before.st_mtime_ns)


def test_replacement_during_collection_is_rejected(tmp_path):
    path = tmp_path / 'manifest.json'
    original = make_manifest('isolated')
    path.write_bytes(original)
    retained = tmp_path / 'original'
    os.link(path, retained)
    replacement = tmp_path / 'replacement'
    replacement_raw = make_manifest('timed')
    replacement.write_bytes(replacement_raw)
    # In the child, replace the pathname immediately after the descriptor's
    # second fstat. This forces the race without scheduling assumptions.
    hooks = tmp_path / 'hooks'
    hooks.mkdir()
    (hooks / 'sitecustomize.py').write_text('''\
import os
_original = os.fstat
_target = os.stat(os.environ['TEST_MANIFEST'])
_calls = 0
def fstat(fd):
    global _calls
    result = _original(fd)
    if (result.st_dev, result.st_ino) == (_target.st_dev, _target.st_ino):
        _calls += 1
        if _calls == 2:
            os.replace(os.environ['TEST_REPLACEMENT'], os.environ['TEST_MANIFEST'])
    return result
os.fstat = fstat
''')
    env = os.environ.copy()
    env['PYTHONPATH'] = str(hooks) + os.pathsep + env.get('PYTHONPATH', '')
    env['TEST_MANIFEST'] = str(path)
    env['TEST_REPLACEMENT'] = str(replacement)
    assert_invalid(run_cli(path, env))
    assert not replacement.exists()
    assert retained.read_bytes() == original
    assert path.read_bytes() == replacement_raw
