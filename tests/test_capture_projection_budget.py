"""Capture budgets are charged as projected records are produced."""
import gzip
import json

import pytest

import jev_factorio.acceptance_capture as capture_module
from jev_factorio.acceptance_io import canonical, sha256
from jev_factorio.wait_record_codec import MARKER
from test_acceptance_capture_waits import SECRET, streams


def output_budget(monkeypatch, gameplay, limit):
    # Decouple the injected projection limit from the physical input limit.
    stable_read = capture_module.stable_read
    def read(path, maximum=capture_module.MAX_JSON, **kwargs):
        if path == gameplay:
            return stable_read(path, 256 * 1024 * 1024, **kwargs)
        return stable_read(path, maximum, **kwargs)
    monkeypatch.setattr(capture_module, 'stable_read', read)
    monkeypatch.setattr(capture_module, 'MAX_LOG', limit)


def test_compact_and_full_exact_fit(tmp_path, monkeypatch):
    args, rows, full, compact, _ = streams(tmp_path)
    results = []
    for label, source in [('baseline', full), ('compact_baseline', compact)]:
        args['gameplay'].write_bytes(source)
        args['output'] = tmp_path / label
        manifest = capture_module.capture(**args, environ={'API_KEY': SECRET})
        verified = capture_module.verify(args['output'])
        payload = gzip.decompress((args['output'] / 'gameplay.jsonl.gz').read_bytes())
        assert manifest['source_gameplay_sha256'] == sha256(source)
        assert manifest['records'] == len(rows)
        assert manifest['decompressed_bytes'] == len(payload)
        assert manifest['decompressed_sha256'] == sha256(payload)
        results.append((manifest, verified['rows'], payload))
    assert results[0][1:] == results[1][1:]
    assert results[0][0]['projection_omissions'] == results[1][0]['projection_omissions']
    output_budget(monkeypatch, args['gameplay'], len(results[0][2]))
    for label, source in [('exact_full', full), ('exact_compact', compact)]:
        args['gameplay'].write_bytes(source)
        args['output'] = tmp_path / label
        manifest = capture_module.capture(**args, environ={'API_KEY': SECRET})
        assert manifest['decompressed_bytes'] == len(results[0][2])
        assert capture_module.verify(args['output'])['rows'] == results[0][1]


@pytest.mark.parametrize('compact_source', [False, True])
def test_overflow_stops_projection_before_late_rows(tmp_path, monkeypatch, compact_source):
    args, rows, full, compact, _ = streams(tmp_path)
    args['gameplay'].write_bytes(compact if compact_source else full)
    count = 0
    original = capture_module.project_record
    def project(*args, **kwargs):
        nonlocal count
        count += 1
        return original(*args, **kwargs)
    monkeypatch.setattr(capture_module, 'project_record', project)
    output_budget(monkeypatch, args['gameplay'], 1)
    with pytest.raises(ValueError, match='Projected gameplay exceeds capture budget'):
        capture_module.capture(**args, environ={'API_KEY': SECRET})
    assert count == 1 < len(rows)
    assert not args['output'].exists()


def test_damaged_late_reference_does_not_complete(tmp_path):
    args, _, _, _, lines = streams(tmp_path)
    delta = json.loads(lines[1])
    delta[MARKER]['anchor_sha256'] = '0' * 64
    args['gameplay'].write_bytes(lines[0] + canonical(delta) + lines[2])
    with pytest.raises(ValueError, match='unreconstructable gameplay'):
        capture_module.capture(**args)
    assert not args['output'].exists()


@pytest.mark.parametrize('bad', [b'', b'{}', b'{}\n\n'])
def test_incomplete_or_empty_input_does_not_complete(tmp_path, bad):
    args, _, _, _, _ = streams(tmp_path)
    args['gameplay'].write_bytes(bad)
    with pytest.raises(ValueError):
        capture_module.capture(**args)
    assert not args['output'].exists()


def test_long_compact_stream_overflows_before_damaged_late_reference(tmp_path, monkeypatch):
    from copy import deepcopy
    from jev_factorio.research_log import Redactor
    from collections import Counter
    from jev_factorio.wait_record_codec import Encoder, encode_line

    args, rows, _, _, _ = streams(tmp_path)
    encoder = Encoder('gameplay')
    lines = []
    for tick in range(30):
        row = deepcopy(rows[0])
        row['tick'] = row['state']['tick'] = row['after_state']['tick'] = tick
        prepared = encoder.prepare(row, wait=tick > 0)
        line = encode_line(prepared)
        encoder.commit(prepared, len(line))
        lines.append(line)
    late = next(i for i in range(20, len(lines)) if MARKER.encode() in lines[i])
    damaged = json.loads(lines[late])
    damaged[MARKER]['anchor_sha256'] = '0' * 64
    lines[late] = canonical(damaged)
    args['gameplay'].write_bytes(b''.join(lines))
    calls = 0
    original = capture_module.project_record
    def project(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)
    first_size = len(canonical(original(rows[0], Redactor({}), Counter())))
    monkeypatch.setattr(capture_module, 'project_record', project)
    output_budget(monkeypatch, args['gameplay'], first_size * 2)
    with pytest.raises(ValueError, match='Projected gameplay exceeds capture budget'):
        capture_module.capture(**args, environ={})
    assert calls == 3
    assert not args['output'].exists()
    monkeypatch.setattr(capture_module, 'MAX_LOG', 256 * 1024 * 1024)
    with pytest.raises(ValueError, match='unreconstructable gameplay'):
        capture_module.capture(**args, environ={})
    assert not args['output'].exists()


def test_record_limit_remains_enforced(tmp_path, monkeypatch):
    args, _, _, compact, _ = streams(tmp_path)
    args['gameplay'].write_bytes(compact)
    monkeypatch.setattr(capture_module, 'MAX_RECORDS', 2)
    with pytest.raises(ValueError, match='unreconstructable gameplay'):
        capture_module.capture(**args)
    assert not args['output'].exists()
