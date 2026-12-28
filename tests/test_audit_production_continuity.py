"""Production deltas require complete, monotonic observation evidence."""
import gzip
import hashlib
import json

import pytest

from jev_factorio.evidence_audit import audit_bundle, measurements
from test_evidence_audit import bundle, encoded, records, rehash


def set_counters(rows, counters):
    for state, value in zip((row[key] for row in rows for key in ('state', 'after_state')), counters):
        if value is None:
            state['factory'].pop('produced', None)
        else:
            state['factory']['produced'] = value


def bundle_metrics(root, rows):
    raw = b''.join(encoded(row) for row in rows)
    (root / 'gameplay-recent.jsonl.gz').write_bytes(gzip.compress(raw, mtime=0))
    path = root / 'capture-manifest.json'
    manifest = json.loads(path.read_text())
    manifest['stored_gameplay'] = {'uncompressed_bytes': len(raw),
                                   'uncompressed_sha256': hashlib.sha256(raw).hexdigest()}
    path.write_bytes(encoded(manifest))
    rehash(root)
    return audit_bundle(root)['metrics']


@pytest.mark.parametrize('counters,expected', [
    ([{'iron': 10}, {'iron': 3}, {'iron': 12}, {'iron': 15}], None),
    ([{'iron': 10}, {'iron': 12}, {'iron': 2}, {'iron': 15}], None),
    ([{'iron': 10}, None, {'iron': 12}, {'iron': 15}], None),
    ([None, {'iron': 10}, {'iron': 12}, {'iron': 15}], None),
    ([{'iron': 10}, {'iron': 10}, {'iron': 10}, {'iron': 10}], {'iron': 0}),
    ([{'iron': 10}, {'iron': 11}, {'iron': 12}, {'iron': 15}], {'iron': 5}),
    ([{'iron': 2}, {'iron': 3, 'copper': 1}, {'iron': 3, 'copper': 2},
      {'iron': 5, 'copper': 4}], {'iron': 3, 'copper': 4}),
    ([{'iron': 2, 'copper': 2}, {'iron': 3, 'copper': 1},
      {'iron': 4, 'copper': 3}, {'iron': 5, 'copper': 4}], None),
    ([{'iron': 2}, {}, {'iron': 3}, {'iron': 4}], None),
    ([{}, {}, {}, {}], {}),
])
@pytest.mark.parametrize('via_bundle', [False, True])
def test_continuity(bundle, counters, expected, via_bundle):
    rows = records()
    set_counters(rows, counters)
    result = bundle_metrics(bundle, rows) if via_bundle else measurements(rows)
    assert result['native_production_counter_delta'] == expected
    assert result['useful_downstream_production_verified'] is None
    assert result['acceptance_status'] == 'not_a_native_acceptance_run'


@pytest.mark.parametrize('invalid', [True, -1, '3', None, float('inf'), float('nan')])
@pytest.mark.parametrize('index', range(4))
def test_invalid_numeric_evidence_is_rejected_even_with_missing_coverage(invalid, index):
    rows = records()
    counters = [{'iron': 1}, {'iron': 2}, {'iron': 3}, {'iron': 4}]
    counters[index] = {'iron': invalid}
    counters[(index + 1) % 4] = None
    set_counters(rows, counters)
    with pytest.raises(ValueError, match='Invalid native production counters'):
        measurements(rows)


def test_bundle_rejects_invalid_intermediate_counter(bundle):
    rows = records()
    set_counters(rows, [{'iron': 1}, {'iron': True}, {'iron': 3}, {'iron': 4}])
    with pytest.raises(ValueError, match='Invalid native production counters'):
        bundle_metrics(bundle, rows)
