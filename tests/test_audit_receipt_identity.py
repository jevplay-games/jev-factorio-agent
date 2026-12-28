"""Receipt identities retain their complete typed JSON across observations."""
from copy import deepcopy
import gzip
import hashlib
import json

import pytest

from jev_factorio.evidence_audit import audit_bundle, measurements
from test_evidence_audit import bundle, encoded, records, rehash


def receipt_maps(rows):
    return [row[key]['factory']['receipts'] for row in rows for key in ('state', 'after_state')]


@pytest.mark.parametrize('identity', ['old', 'new'])
@pytest.mark.parametrize('original,changed', [
    ({'quantity': 1}, {'quantity': True}),
    ({'extracting': False}, {'extracting': 0}),
    ({'unit_number': 17}, {'unit_number': 18}),
    ({'extracting': False}, {'extracting': True}),
    ({'detail': {'values': [1, {'flag': False}]}},
     {'detail': {'values': [1, {'flag': 0}]}}),
    ({'detail': {'values': [1]}}, {'detail': {'values': [1.0]}}),
])
def test_conflicts_after_disappearance(identity, original, changed):
    rows = records()
    maps = receipt_maps(rows)
    for mapping in maps:
        if identity in mapping:
            mapping[identity] = {**mapping[identity], **deepcopy(original)}
    maps[2].pop(identity)
    maps[3][identity] = {**maps[3][identity], **deepcopy(changed)}
    with pytest.raises(ValueError, match='Conflicting receipt identity'):
        measurements(rows)


def test_reordered_objects_remain_equal_and_count_only_new_receipts():
    rows = records()
    maps = receipt_maps(rows)
    for mapping in maps:
        for identity, receipt in list(mapping.items()):
            mapping[identity] = {**receipt, 'detail': {'a': [1, True], 'b': {'x': 0, 'y': None}}}
    maps[2].clear()
    for identity, receipt in list(maps[3].items()):
        maps[3][identity] = dict(reversed(list(receipt.items())))
        maps[3][identity]['detail'] = {'b': {'y': None, 'x': 0}, 'a': [1, True]}
    result = measurements(rows)
    assert result['newly_observed_transfer_receipts'] == {'insert': 1}
    assert result['newly_observed_transfer_units'] == {'insert:iron-ore': 3}
    assert result['small_transfer_receipts_le_5'] == 1


def test_unknown_baseline_still_detects_later_conflict():
    rows = records()
    maps = receipt_maps(rows)
    del rows[0]['state']['factory']['receipts']
    maps[2].clear()
    maps[3]['new'] = {**maps[3]['new'], 'extracting': 0}
    with pytest.raises(ValueError, match='Conflicting receipt identity'):
        measurements(rows)


def test_unknown_baseline_keeps_totals_unknown_after_reuse():
    rows = records()
    maps = receipt_maps(rows)
    del rows[0]['state']['factory']['receipts']
    maps[2].clear()
    result = measurements(rows)
    assert result['newly_observed_transfer_receipts'] is None
    assert result['newly_observed_transfer_units'] is None
    assert result['small_transfer_receipts_le_5'] is None


def test_checksummed_bundle_rejects_typed_receipt_conflict(bundle):
    rows = records()
    maps = receipt_maps(rows)
    maps[2].clear()
    maps[3]['old'] = {**maps[3]['old'], 'extracting': 0}
    raw = b''.join(encoded(row) for row in rows)
    (bundle / 'gameplay-recent.jsonl.gz').write_bytes(gzip.compress(raw, mtime=0))
    manifest_path = bundle / 'capture-manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['stored_gameplay'] = {'uncompressed_bytes': len(raw),
                                   'uncompressed_sha256': hashlib.sha256(raw).hexdigest()}
    manifest_path.write_bytes(encoded(manifest))
    rehash(bundle)
    with pytest.raises(ValueError, match='Conflicting receipt identity'):
        audit_bundle(bundle)
