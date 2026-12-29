"""Duplicate identities use instants while preserving capture text."""
from copy import deepcopy
import subprocess
import sys

import pytest

from jev_factorio.evidence_audit import audit_bundle, measurements
from test_evidence_audit import encoded, rehash
from test_wait_bundle_equivalence import jsonline, logical_records, make_bundle


@pytest.mark.parametrize('first,second', [
    ('2026-09-23T20:00:00Z', '2026-09-23T20:00:00+00:00'),
    ('2026-09-23T20:00:00.100Z', '2026-09-23T20:00:00.100000+00:00'),
    ('2026-09-23T20:00:00+00:00', '2026-09-23T22:30:00+02:30'),
])
def test_same_execution_tick_and_instant_is_duplicate(first, second):
    row = logical_records()[0]
    row['recorded_at_utc'] = first
    replay = deepcopy(row)
    replay['recorded_at_utc'] = second
    with pytest.raises(ValueError, match='Duplicate gameplay'):
        measurements([row, replay])


@pytest.mark.parametrize('change', ['execution', 'microsecond', 'tick'])
def test_distinct_identity_components_are_counted(change):
    row = logical_records()[0]
    row['recorded_at_utc'] = '2026-09-23T20:00:00.100000Z'
    other = deepcopy(row)
    if change == 'execution':
        other['execution_id'] = 'another-execution'
    elif change == 'microsecond':
        other['recorded_at_utc'] = '2026-09-23T20:00:00.100001+00:00'
    else:
        other['tick'] += 1
    result = measurements([row, other])
    assert result['records'] == 2
    assert result['model_calls_reported'] == 2
    assert result['model_usage']['input_tokens']['total'] == 24
    assert result['first_record_utc'] == row['recorded_at_utc']
    assert result['last_record_utc'] == other['recorded_at_utc']


def test_rehashed_duplicate_bundle_and_cli_reject_without_report(tmp_path):
    row = logical_records()[0]
    row['recorded_at_utc'] = '2026-09-23T20:00:00Z'
    replay = deepcopy(row)
    replay['recorded_at_utc'] = '2026-09-23T22:30:00+02:30'
    rows = [row, replay]
    bundle = make_bundle(tmp_path / 'capture', rows, list(map(jsonline, rows)))
    with pytest.raises(ValueError, match='Duplicate gameplay'):
        audit_bundle(bundle)
    output = tmp_path / 'report.json'
    result = subprocess.run([sys.executable, '-m', 'jev_factorio.evidence_audit',
                             str(bundle), '--output', str(output)], capture_output=True, text=True)
    assert result.returncode == 2
    assert 'Capture audit failed' in result.stderr
    assert not result.stdout and not output.exists()


def test_projection_requires_exact_timestamp_text(tmp_path):
    rows = logical_records()[:2]
    bundle = make_bundle(tmp_path / 'capture', rows, list(map(jsonline, rows)))
    timeline = bundle / 'gameplay-timeline.jsonl'
    import json
    projected = [json.loads(line) for line in timeline.read_text().splitlines()]
    projected[0]['recorded_at_utc'] = projected[0]['recorded_at_utc'].replace('+00:00', 'Z')
    timeline.write_bytes(b''.join(map(encoded, projected)))
    rehash(bundle)
    with pytest.raises(ValueError, match='Timeline disagrees'):
        audit_bundle(bundle)
