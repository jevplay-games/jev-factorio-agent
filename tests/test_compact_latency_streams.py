"""Offline latency parity for full and reconstructable gameplay waits."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import gzip
import json

import pytest

from jev_factorio.latency_report import analyze
from jev_factorio.observation import ObservationProfile
from jev_factorio.wait_record_codec import Encoder, MARKER, MAX_REFERENCE_ROWS, encode_line


def captures(*, mismatch_at=None):
    # Deterministic clock samples exercise a real nested observation profile.
    wall = iter(range(0, 1000, 10))
    cpu = iter(range(0, 1000, 2))
    profile = ObservationProfile(clock=lambda: next(wall), cpu_clock=lambda: next(cpu))
    profile.subcall('entities', lambda: profile.rpc('other', lambda: 'private evidence'))
    summary = profile.summary()
    encoder = Encoder('gameplay')
    rows, lines, deltas = [], [], []
    recorded = datetime(2026, 1, 1, tzinfo=timezone.utc)
    for index in range(19):
        gap = index % 3 + 1
        observe = recorded + timedelta(seconds=gap)
        recorded = observe + timedelta(seconds=5)
        row = {
            'session_id': 'private-session', 'process_id': 'private-process',
            'code_revision': {'commit': 'a' * 40, 'source_sha256': 'b' * 64}, 'tick': index,
            'recorded_at_utc': recorded.isoformat(),
            'state': {'tick': index, 'evidence': ['repeated-evidence'] * 400},
            'after_state': {'tick': index, 'evidence': ['repeated-evidence'] * 400},
            'observation_profiles': [deepcopy(summary)],
            'phases': [
                {'stage': 'observe', 'status': 'started', 'at_utc': observe.isoformat(),
                 'seconds': None, 'error_code': None},
                {'stage': 'observe', 'status': 'returned', 'at_utc': observe.isoformat(),
                 'seconds': index % 4 + 1, 'error_code': None},
            ],
            'outcome': 'new decision' if index == 15 else 'waiting',
        }
        if index == mismatch_at:
            row['phases'][1]['at_utc'] = row['recorded_at_utc']
        prepared = encoder.prepare(row, wait=index not in (0, 15))
        line = encode_line(prepared)
        encoder.commit(prepared, len(line))
        rows.append(row)
        lines.append(line)
        deltas.append(prepared.is_delta)
    return rows, lines, deltas


def write_capture(path, data, compressed):
    if compressed:
        path.write_bytes(gzip.compress(data, mtime=0))
    else:
        path.write_bytes(data)
    return path


@pytest.mark.parametrize('compressed', [False, True], ids=['jsonl', 'gzip'])
def test_latency_report_matches_full_stream_across_anchor_changes(tmp_path, compressed):
    rows, lines, deltas = captures()
    assert deltas[1:MAX_REFERENCE_ROWS + 1] == [True] * MAX_REFERENCE_ROWS
    assert not deltas[MAX_REFERENCE_ROWS + 1]  # Retention window forces a new anchor.
    assert deltas[MAX_REFERENCE_ROWS + 2]
    assert not deltas[15] and deltas[16]  # A new decision anchors subsequent waits.
    assert all((MARKER in json.loads(line)) == delta for line, delta in zip(lines, deltas))
    suffix = '.jsonl.gz' if compressed else '.jsonl'
    full = b''.join(json.dumps(row, sort_keys=True).encode() + b'\n' for row in rows)
    compact = b''.join(lines)
    assert len(compact) < len(full)
    expected = analyze(write_capture(tmp_path / ('full' + suffix), full, compressed))
    actual = analyze(write_capture(tmp_path / ('compact' + suffix), compact, compressed))
    assert actual == expected
    assert actual['records'] == actual['observation_profiles'] == actual['reconciled_partitions'] == 19
    assert actual['distributions']['phase_inclusive:observe'] == {
        'count': 19, 'median_ns': 2_000_000_000, 'p95_ns': 4_000_000_000,
        'total_ns': 46_000_000_000,
    }
    assert actual['distributions']['record_utc_to_next_observe_utc_gap'] == {
        'count': 18, 'median_ns': 2_000_000_000, 'p95_ns': 3_000_000_000,
        'total_ns': 36_000_000_000,
    }
    assert 'private' not in json.dumps(actual)


@pytest.mark.parametrize('compressed', [False, True], ids=['jsonl', 'gzip'])
@pytest.mark.parametrize('damage', ['missing', 'changed'])
def test_latency_report_rejects_missing_or_changed_anchor(tmp_path, compressed, damage):
    _, lines, _ = captures()
    if damage == 'missing':
        lines = lines[1:]
    else:
        anchor = json.loads(lines[0])
        anchor['state']['evidence'][0] = 'changed evidence'
        lines[0] = json.dumps(anchor).encode() + b'\n'
    path = tmp_path / ('damaged.jsonl.gz' if compressed else 'damaged.jsonl')
    with pytest.raises(ValueError, match='Invalid latency record'):
        analyze(write_capture(path, b''.join(lines), compressed))


def test_latency_report_rejects_mismatched_completion_in_compact_wait(tmp_path):
    _, lines, deltas = captures(mismatch_at=1)
    assert deltas[1]
    path = tmp_path / 'mismatched.jsonl'
    path.write_bytes(b''.join(lines[:2]))
    with pytest.raises(ValueError, match='^Invalid latency record at line 2$'):
        analyze(path)
