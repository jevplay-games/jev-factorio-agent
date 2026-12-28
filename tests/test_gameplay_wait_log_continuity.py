"""Gameplay wait references follow the file actually appended by the controller."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from jev_factorio.wait_record_codec import MARKER, decode_jsonl
from test_solid_route_integration import Backend, controller


@pytest.fixture
def writer(tmp_path):
    backend = Backend()
    loop = controller(backend, tmp_path)
    loop.log_file = tmp_path / 'gameplay.jsonl'
    loop.provenance['code_revision'] = {'commit': 'a' * 40, 'source_sha256': 'b' * 64}
    loop._planning_diagnostics = {'facts': ['stable observation'] * 1000}
    def record(tick, wait=True):
        state = deepcopy(backend.state)
        state.tick = tick
        loop._compact_next_record = wait
        return loop._record(state, 'observe', 'blocked wait')
    return loop, record


def wire(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


@pytest.mark.parametrize('change', ['truncate', 'replace', 'remove', 'append'])
def test_discontinuous_file_starts_new_anchor_and_compresses_again(writer, tmp_path, change):
    loop, record = writer
    path = loop.log_file
    initial = [record(1, False), record(2), record(3)]
    assert [MARKER in row for row in wire(path)] == [False, True, True]
    assert decode_jsonl(path.read_bytes(), 'gameplay') == initial
    if change == 'truncate':
        path.write_bytes(b'')
    elif change == 'replace':
        # Preserve a valid independent stream of equal physical size.
        replacement = tmp_path / 'replacement'
        replacement.write_bytes(path.read_bytes())
        replacement.replace(path)
    elif change == 'remove':
        path.unlink()
    else:
        with path.open('ab') as stream:
            stream.write(b'\n')
    offset = path.stat().st_size if path.exists() else 0
    fresh = [record(4), record(5), record(6)]
    raw = path.read_bytes()[offset:]
    assert [MARKER in json.loads(line) for line in raw.splitlines()] == [False, True, True]
    assert decode_jsonl(raw, 'gameplay') == fresh
    assert loop._wait_record_encoder.bytes_since_anchor == len(raw)


@pytest.mark.parametrize('failure', ['open', 'write', 'short', 'close', 'write_and_close'])
def test_failed_append_resets_anchor_and_next_write_is_full(writer, monkeypatch, failure):
    loop, record = writer
    path = loop.log_file
    record(1, False)
    record(2)
    original_open = Path.open
    error = OSError('injected logging failure')

    class FailingStream:
        def __init__(self, stream):
            self.stream = stream
        def close(self):
            self.stream.close()
            if failure in ('close', 'write_and_close'):
                raise OSError('injected close failure') if failure == 'write_and_close' else error
        def fileno(self):
            return self.stream.fileno()
        def write(self, data):
            if failure in ('write', 'write_and_close'):
                raise error
            if failure == 'short':
                return self.stream.write(data[:7])
            return self.stream.write(data)

    def failing_open(target, *args, **kwargs):
        if target == path:
            if failure == 'open':
                raise error
            return FailingStream(original_open(target, *args, **kwargs))
        return original_open(target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', failing_open)
        with pytest.raises(OSError) as exc:
            record(3)
        if failure != 'short':
            assert exc.value is error
    offset = path.stat().st_size
    fresh = [record(4), record(5)]
    raw = path.read_bytes()[offset:]
    assert [MARKER in json.loads(line) for line in raw.splitlines()] == [False, True]
    assert decode_jsonl(raw, 'gameplay') == fresh
