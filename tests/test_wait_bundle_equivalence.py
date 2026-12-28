"""Audit equivalent synthetic full and anchored-wait capture bundles."""
from copy import deepcopy
import gzip
import hashlib
import json
import subprocess
import sys

import pytest

from jev_factorio import evidence_audit
from jev_factorio.performance import PerformanceCounters
from jev_factorio.wait_record_codec import Encoder, MARKER, encode_line


def jsonline(value):
    return (json.dumps(value, sort_keys=True, allow_nan=False) + '\n').encode()


def logical_records():
    receipt = {'item': 'iron-ore', 'quantity': 3, 'unit_number': 17, 'extracting': False}
    counters = PerformanceCounters()
    counters.call('observation', 20)
    base = {
        'session_id': 'synthetic', 'process_id': 123, 'policy': 'hybrid',
        'code_revision': {'commit': 'a' * 40, 'source_sha256': 'b' * 64},
        'run_id': 'run', 'segment_id': 'segment', 'execution_id': 'execution',
        'action': 'observe', 'outcome': 'waiting', 'verified': True,
        'model_call': False, 'performance': counters.snapshot(), 'phases': [],
        'persistent_recovery': {'phase': 'waiting_for_changed_game_evidence'},
        'state': {'tick': 10, 'player_position': [0, 0], 'researched': [],
                  'factory': {'receipts': {'old': receipt}, 'produced': {'iron-plate': 3}},
                  'evidence': ['ore', 'belt', 'furnace'] * 400},
    }
    base['after_state'] = deepcopy(base['state'])
    rows = []
    for index in range(4):
        row = deepcopy(base)
        row['tick'] = 10 + index
        row['recorded_at_utc'] = f'2026-09-23T20:00:0{index}+00:00'
        for key in ('state', 'after_state'):
            row[key]['tick'] = row['tick']
            if index:
                row[key]['player_position'] = [3, 0]
                row[key]['factory']['receipts']['new'] = deepcopy(receipt)
                row[key]['factory']['produced']['iron-plate'] = 5
        if index == 0:
            row['model_call'] = True
            row['usage'] = {'input_tokens': 12, 'output_tokens': 4}
        rows.append(row)
    return rows


def compact_lines(rows):
    encoder = Encoder('gameplay')
    lines = []
    for index, row in enumerate(rows):
        prepared = encoder.prepare(row, wait=index in (1, 2))
        assert prepared.is_delta == (index in (1, 2))
        line = encode_line(prepared)
        encoder.commit(prepared, len(line))
        lines.append(line)
    return lines


def make_bundle(root, rows, lines):
    root.mkdir()
    raw = b''.join(lines)
    supervisor = [{'event': 'process_started'}]
    files = {
        'gameplay-recent.jsonl.gz': gzip.compress(raw, mtime=0),
        'gameplay-timeline.jsonl': b''.join(jsonline({key: row[key] for key in
            ('recorded_at_utc', 'tick', 'action', 'outcome', 'verified')}) for row in rows),
        'supervisor-events-recent.jsonl': b''.join(map(jsonline, supervisor)),
        'controller-snapshot.json': jsonline({'source_commit': 'a' * 40}),
        'README.md': b'Synthetic capture.\n', 'NOTE.md': b'Synthetic note.\n',
        'capture-manifest.json': jsonline({
            'stored_gameplay': {'uncompressed_bytes': len(raw),
                                'uncompressed_sha256': hashlib.sha256(raw).hexdigest()},
            'gameplay_records': len(rows), 'supervisor_events': len(supervisor),
            'first_record_utc': rows[0]['recorded_at_utc'],
            'last_record_utc': rows[-1]['recorded_at_utc'],
        }),
    }
    for name, data in files.items():
        (root / name).write_bytes(data)
    (root / 'SHA256SUMS').write_text(''.join(
        f'{hashlib.sha256(data).hexdigest()}  {name}\n' for name, data in sorted(files.items())))
    return root


def test_full_and_compact_capture_audits_match(tmp_path):
    rows = logical_records()
    compact = compact_lines(rows)
    full_bundle = make_bundle(tmp_path / 'full', rows, list(map(jsonline, rows)))
    compact_bundle = make_bundle(tmp_path / 'compact', rows, compact)
    full = evidence_audit.audit_bundle(full_bundle)
    packed = evidence_audit.audit_bundle(compact_bundle)

    assert full['metrics'] == packed['metrics']
    assert full['controller_overhead'] == packed['controller_overhead']
    assert full['supervisor_event_counts'] == packed['supervisor_event_counts']
    assert full['timeline_matches_gameplay'] and packed['timeline_matches_gameplay']
    assert full['gzip_integrity_checked'] and packed['gzip_integrity_checked']
    assert full['decompressed_sha256'] != packed['decompressed_sha256']
    assert full['decompressed_bytes'] > packed['decompressed_bytes']
    metrics = packed['metrics']
    assert metrics['records'] == 4
    assert metrics['newly_observed_transfer_receipts'] == {'insert': 1}
    assert metrics['newly_observed_transfer_units'] == {'insert:iron-ore': 3}
    assert metrics['small_transfer_receipts_le_5'] == 1
    assert metrics['transfer_receipt_coverage']['observations_with_receipts'] == 8
    assert metrics['sampled_travel_lower_bound'] == {
        'tiles': 3.0, 'known_legs': 7, 'unknown_legs': 0, 'actual_path_distance': None}
    assert metrics['model_usage']['input_tokens']['total'] == 12
    assert metrics['model_usage']['output_tokens']['total'] == 4
    assert metrics['native_production_counter_delta'] == {'iron-plate': 2}
    overhead = packed['controller_overhead']
    assert overhead['records'] == overhead['instrumented_records'] == 4
    assert overhead['calls']['observation']['count'] == 4
    assert overhead['calls']['observation']['total_ns'] == 80


def test_missing_anchor_rejected_before_totals(tmp_path, monkeypatch):
    rows = logical_records()
    lines = compact_lines(rows)
    assert MARKER in json.loads(lines[1])
    bundle = make_bundle(tmp_path / 'missing-anchor', rows[1:], lines[1:])
    # The rebuilt manifest and checksums describe the damaged physical stream.
    manifest = json.loads((bundle / 'capture-manifest.json').read_bytes())
    raw = gzip.decompress((bundle / 'gameplay-recent.jsonl.gz').read_bytes())
    assert manifest['stored_gameplay'] == {'uncompressed_bytes': len(raw),
        'uncompressed_sha256': hashlib.sha256(raw).hexdigest()}
    for line in (bundle / 'SHA256SUMS').read_text().splitlines():
        digest, name = line.split('  ')
        assert hashlib.sha256((bundle / name).read_bytes()).hexdigest() == digest
    monkeypatch.setattr(evidence_audit, 'measurements', lambda rows: pytest.fail('reported totals'))
    with pytest.raises(ValueError, match='unreconstructable') as error:
        evidence_audit.audit_bundle(bundle)
    assert 'anchor' in str(error.value.__cause__)
    output = tmp_path / 'report.json'
    result = subprocess.run([sys.executable, '-m', 'jev_factorio.evidence_audit',
                             str(bundle), '--output', str(output)], capture_output=True, text=True)
    assert result.returncode == 2
    assert not result.stdout and not output.exists()
    assert 'Capture audit failed' in result.stderr
