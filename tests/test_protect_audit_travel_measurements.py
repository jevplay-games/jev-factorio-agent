"""Travel coverage remains conservative for unrepresentable coordinates."""
import gzip
import hashlib
import json
import math
import subprocess
import sys

import pytest

from jev_factorio.evidence_audit import audit_bundle, measurements
from test_evidence_audit import bundle, encoded, records, rehash


def with_positions(positions):
    rows = records()
    for state, position in zip((rows[0]['state'], rows[0]['after_state'],
                                rows[1]['state'], rows[1]['after_state']), positions):
        state['player_position'] = position
    rows[0]['model_call'] = True
    rows[0]['usage'] = {'input_tokens': 12, 'output_tokens': 4}
    return rows


@pytest.mark.parametrize('positions,tiles,known,unknown', [
    ([[0, 0], [10**400, 0], [3, 4], [6, 8]], 5, 1, 2),
    ([[1e308, 0], [-1e308, 0], [0, 0], [3, 4]], 1e308, 2, 1),
    ([[0, 0], [1e308, 0], [0, 0], [3, 4]], 1e308, 2, 1),
    ([[0, 0], [3, 4], None, [100, 100]], 5, 1, 2),
])
def test_unrepresentable_travel_is_unknown_and_recovers(positions, tiles, known, unknown):
    rows = with_positions(positions)
    baseline = with_positions([[0, 0], [0, 0], [0, 0], [0, 0]])
    result = measurements(rows)
    travel = result['sampled_travel_lower_bound']
    assert travel == {'tiles': tiles, 'known_legs': known, 'unknown_legs': unknown,
                      'actual_path_distance': None}
    assert math.isfinite(travel['tiles'])
    for key in ('model_usage', 'newly_observed_transfer_receipts',
                'newly_observed_transfer_units', 'small_transfer_receipts_le_5',
                'transfer_receipt_coverage'):
        assert result[key] == measurements(baseline)[key]
    json.dumps(result, allow_nan=False)


def test_invalid_position_does_not_bypass_observation_order():
    rows = with_positions([[0, 0], [10**400, 0], [3, 4], [6, 8]])
    rows[0]['after_state']['tick'] = 9
    with pytest.raises(ValueError, match='Observation tick regressed'):
        measurements(rows)


def test_audit_bundle_and_cli_emit_strict_json(bundle, tmp_path):
    rows = with_positions([[0, 0], [10**400, 0], [3, 4], [6, 8]])
    raw = b''.join(encoded(row) for row in rows)
    (bundle / 'gameplay-recent.jsonl.gz').write_bytes(gzip.compress(raw, mtime=0))
    manifest_path = bundle / 'capture-manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['stored_gameplay'] = {'uncompressed_bytes': len(raw),
                                  'uncompressed_sha256': hashlib.sha256(raw).hexdigest()}
    manifest_path.write_bytes(encoded(manifest))
    rehash(bundle)
    result = audit_bundle(bundle)
    assert result['metrics']['sampled_travel_lower_bound']['tiles'] == 5
    json.dumps(result, allow_nan=False)
    output = tmp_path / 'report.json'
    subprocess.run([sys.executable, '-m', 'jev_factorio.evidence_audit', str(bundle),
                    '--output', str(output)], check=True)
    parsed = json.loads(output.read_text(), parse_constant=lambda x: pytest.fail(x))
    assert parsed == result
