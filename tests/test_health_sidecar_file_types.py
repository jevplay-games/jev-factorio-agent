"""Provider sidecars must fail closed on unsafe filesystem entries."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

from jev_factorio.operational_safety import SafetyStateError, read_json
from jev_factorio.provider_health import ProviderCircuit


class Client:
    model = "test-model"
    base_url = "test-provider"

    def __init__(self):
        self.calls = 0

    def evaluate(self, state, questions):
        self.calls += 1
        return {}


@pytest.mark.skipif(os.name != "posix", reason="POSIX file types")
@pytest.mark.parametrize("kind", ["fifo", "directory", "symlink"])
@pytest.mark.parametrize("sidecar", ["health", "authorization"])
def test_unsafe_sidecar_fails_without_dispatch_or_mutation(tmp_path, kind, sidecar):
    # A subprocess timeout makes a blocking FIFO open a deterministic failure.
    script = r'''
import os, pathlib, sys
from jev_factorio.operational_safety import SafetyStateError
from jev_factorio.provider_health import ProviderCircuit
class Client:
    model = "test-model"
    base_url = "test-provider"
    calls = 0
    def evaluate(self, state, questions):
        self.calls += 1
        return {}
root = pathlib.Path(sys.argv[1]); kind = sys.argv[2]; sidecar = sys.argv[3]
health = root / "provider.json"
target = root / "target.json"; target.write_bytes(b'{"untouched": true}')
path = health if sidecar == "health" else root / "provider-authorization.json"
if kind == "fifo": os.mkfifo(path)
elif kind == "directory": path.mkdir()
else: path.symlink_to(target)
client = Client()
count = lambda: len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
before = count()
try:
    circuit = ProviderCircuit(client, health)
    if sidecar == "authorization":
        circuit.state.update(phase="cooldown", incident_id="incident")
        circuit.evaluate({}, {})
except SafetyStateError:
    pass
else:
    raise AssertionError("unsafe sidecar accepted")
assert client.calls == 0
assert target.read_bytes() == b'{"untouched": true}'
assert path.is_symlink() if kind == "symlink" else path.exists()
assert not health.exists() if sidecar == "authorization" else True
assert count() == before
'''
    subprocess.run([sys.executable, "-c", script, str(tmp_path), kind, sidecar],
                   check=True, timeout=5)


@pytest.mark.parametrize("replacement", ["regular", "fifo", "symlink"])
@pytest.mark.skipif(os.name != "posix", reason="POSIX file types")
def test_replacement_between_inspection_and_open_is_refused(tmp_path, monkeypatch, replacement):
    path = tmp_path / "provider.json"
    path.write_bytes(b'{}')
    original = tmp_path / "original.json"
    target = tmp_path / "target.json"
    target.write_bytes(b'{"untouched": true}')
    real_open = os.open
    swapped = False

    def replace_then_open(name, flags, *args, **kwargs):
        nonlocal swapped
        if Path(name) == path and not swapped:
            swapped = True
            path.rename(original)
            if replacement == "regular":
                path.write_bytes(b'{"replacement": true}')
            elif replacement == "fifo":
                os.mkfifo(path)
            else:
                path.symlink_to(target)
        return real_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace_then_open)
    client = Client()
    fd_dir = Path('/proc/self/fd')
    before = len(list(fd_dir.iterdir())) if fd_dir.is_dir() else None
    with pytest.raises(SafetyStateError):
        ProviderCircuit(client, path)
    assert swapped and client.calls == 0
    assert original.read_bytes() == b'{}'
    assert target.read_bytes() == b'{"untouched": true}'
    assert len(list(fd_dir.iterdir())) == before if before is not None else True
    if replacement == "regular":
        assert path.read_bytes() == b'{"replacement": true}'


def test_regular_and_missing_controls(tmp_path):
    path = tmp_path / "state.json"
    assert read_json(path) is None
    path.write_bytes(b'{"value": 1}')
    assert read_json(path) == {"value": 1}
    assert path.read_bytes() == b'{"value": 1}'


def test_read_failure_propagates_and_closes_descriptor(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_bytes(b'{}')
    real_fstat = os.fstat
    opened = []
    real_open = os.open

    def capture_open(*args, **kwargs):
        fd = real_open(*args, **kwargs)
        opened.append(fd)
        return fd

    def fail_fstat(fd):
        if fd in opened:
            raise OSError("injected read inspection failure")
        return real_fstat(fd)

    monkeypatch.setattr(os, "open", capture_open)
    monkeypatch.setattr(os, "fstat", fail_fstat)
    with pytest.raises(OSError, match="injected read inspection failure"):
        read_json(path)
    assert len(opened) == 1
    with pytest.raises(OSError):
        real_fstat(opened[0])
    assert path.read_bytes() == b'{}'
