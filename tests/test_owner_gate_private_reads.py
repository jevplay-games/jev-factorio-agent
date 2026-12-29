"""Offline checks for bounded reads at the between-step owner gate."""
import os
import subprocess
import sys

import pytest

from jev_factorio.loop import AgentLoop
from jev_factorio.owner_step_gate import StepGateClosed, _private_file
from test_owner_step_gate import _grant, gate_fixture


def _write_private(path, raw):
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


def test_private_file_at_size_limit(tmp_path):
    raw = b'x' * 4096
    path = _write_private(tmp_path / 'evidence', raw)
    assert _private_file(path, maximum=len(raw)) == raw


@pytest.mark.parametrize('problem', ['symlink', 'permissions', 'owner', 'oversize'])
def test_private_file_rejects_unqualified_inputs(tmp_path, monkeypatch, problem):
    path = _write_private(tmp_path / 'evidence', b'{}')
    maximum = 4096
    if problem == 'symlink':
        target = path
        path = tmp_path / 'link'
        path.symlink_to(target)
    elif problem == 'permissions':
        path.chmod(0o640)
    elif problem == 'owner':
        uid = path.stat().st_uid
        monkeypatch.setattr(os, 'geteuid', lambda: uid + 1)
    elif problem == 'oversize':
        maximum = 1
    with pytest.raises(StepGateClosed):
        _private_file(path, maximum=maximum)


def test_private_file_rejects_fifo_without_waiting_for_writer(tmp_path):
    path = tmp_path / 'evidence'
    os.mkfifo(path, mode=0o600)
    result = subprocess.run(
        [sys.executable, '-c', """
import sys
from pathlib import Path
from jev_factorio.owner_step_gate import StepGateClosed, _private_file

try:
    _private_file(Path(sys.argv[1]))
except StepGateClosed:
    sys.exit(0)
sys.exit('FIFO was accepted')
""", str(path)],
        capture_output=True, text=True, timeout=3, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_private_file_completes_partial_reads(tmp_path, monkeypatch):
    raw = b'private evidence'
    path = _write_private(tmp_path / 'evidence', raw)
    read = os.read
    monkeypatch.setattr(os, 'read', lambda fd, size: read(fd, min(size, 3)))
    assert _private_file(path) == raw


def test_private_file_rejects_early_eof(tmp_path, monkeypatch):
    path = _write_private(tmp_path / 'evidence', b'{}\n')
    read = os.read
    calls = iter((2, 0))
    monkeypatch.setattr(os, 'read', lambda fd, size: read(fd, min(size, next(calls))))
    with pytest.raises(StepGateClosed):
        _private_file(path)


@pytest.mark.parametrize('change', ['replace', 'grow', 'mode', 'mtime'])
def test_private_file_rejects_change_during_read(tmp_path, monkeypatch, change):
    raw = b'private evidence'
    path = _write_private(tmp_path / 'evidence', raw)
    replacement = _write_private(tmp_path / 'replacement', raw)
    original = path.stat()
    read = os.read
    changed = False

    def read_during_change(fd, size):
        nonlocal changed
        chunk = read(fd, size)
        if not changed:
            changed = True
            if change == 'replace':
                replacement.replace(path)
            elif change == 'grow':
                with path.open('ab') as stream:
                    stream.write(b'!')
            elif change == 'mode':
                path.chmod(0o640)
            elif change == 'mtime':
                os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns + 10**9))
        return chunk

    monkeypatch.setattr(os, 'read', read_during_change)
    with pytest.raises(StepGateClosed):
        _private_file(path)
    assert changed


@pytest.mark.parametrize('readback_count', [1, 2], ids=['initial-grant', 'final-grant'])
def test_grant_replaced_during_read_cannot_accept_or_advance_loop(
    gate_fixture, tmp_path, monkeypatch, readback_count,
):
    make_gate, loop, _ = gate_fixture
    steps = []
    readbacks = []
    loop.step = lambda: steps.append('step') or {'verified': True, 'status': 'running'}
    loop.tick_seconds = 0
    loop.terminal = False

    def native_readback(_):
        readbacks.append(True)
        return {'qualified': True, 'session_id': 'session',
                'native_installation': {'profile': 'p'}}

    gate = make_gate(
        sleep=lambda _: _grant(gate.directory / 'step-0001-request.json'),
        native_readback=native_readback,
    )
    grant = gate.directory / 'step-0001-grant.json'
    read = os.read
    replaced = False

    def read_during_replacement(fd, size):
        nonlocal replaced
        chunk = read(fd, size)
        if (not replaced and len(readbacks) == readback_count and grant.exists()
                and os.path.samestat(os.fstat(fd), grant.stat())):
            replacement = _write_private(tmp_path / 'replacement', grant.read_bytes())
            replacement.replace(grant)
            replaced = True
        return chunk

    monkeypatch.setattr(os, 'read', read_during_replacement)
    with pytest.raises(StepGateClosed):
        AgentLoop.run(loop, steps=2, after_step=gate)
    assert replaced
    assert steps == ['step']
    assert (gate.directory / 'step-0001-request.json').is_file()
    assert not (gate.directory / 'step-0001-accepted.json').exists()
