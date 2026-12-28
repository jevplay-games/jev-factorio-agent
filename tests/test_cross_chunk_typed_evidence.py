"""JSON type drift must not be hidden by Python's numeric equality."""
import hashlib
import json

import pytest

from jev_factorio.cross_chunk_acceptance import analyze
from test_cross_chunk_acceptance import fixture, put


def rewrite_rows(root, manifest, index, change):
    chunk = manifest['chunks'][index]
    rows = [json.loads(line) for line in (root / chunk['gameplay']).read_bytes().splitlines()]
    change(rows)
    span = b''.join((json.dumps(row) + '\n').encode() for row in rows)
    (root / chunk['gameplay']).write_bytes(span)
    chunk['end_byte'] = len(span)
    chunk['span_sha256'] = hashlib.sha256(span).hexdigest()
    result = json.loads((root / chunk['owner_result']).read_text())
    result.update(identity=manifest['identity'], span_sha256=chunk['span_sha256'])
    chunk['owner_result_sha256'] = put(root, chunk['owner_result'], result)
    put(root, 'manifest.json', manifest)


def rewrite_checkpoint(root, manifest, index, change):
    chunk = manifest['chunks'][index]
    checkpoint = json.loads((root / chunk['after_checkpoint']).read_text())
    change(checkpoint)
    digest = put(root, chunk['after_checkpoint'], checkpoint)
    chunk['after_sha256'] = digest
    if index + 1 < len(manifest['chunks']):
        manifest['chunks'][index + 1]['before_sha256'] = digest
    for item in manifest['chunks']:
        result = json.loads((root / item['owner_result']).read_text())
        result.update(before_sha256=item['before_sha256'], after_sha256=item['after_sha256'])
        item['owner_result_sha256'] = put(root, item['owner_result'], result)
    put(root, 'manifest.json', manifest)


@pytest.mark.parametrize('mutation,reason', [
    ('actor', 'Native actor/runtime identity drift'),
    ('speed', 'Native actor/runtime identity drift'),
    ('lab_count', 'Exclusive owned lab not observed'),
    ('lab_binding', 'Unbound lab delivery receipt'),
    ('receipt', 'Native receipt identity rewritten'),
    ('treatment', 'Gameplay treatment changed'),
    ('configuration', 'Gameplay treatment changed'),
])
def test_rejects_typed_row_drift(tmp_path, mutation, reason):
    manifest = fixture(tmp_path)
    if mutation in ('actor', 'lab_binding'):
        manifest['identity']['actor_unit'] = 1
        for chunk in manifest['chunks']:
            result = json.loads((tmp_path / chunk['owner_result']).read_text())
            result['identity'] = manifest['identity']
            chunk['owner_result_sha256'] = put(tmp_path, chunk['owner_result'], result)
        for index in range(2):
            def prepare(rows):
                for row in rows:
                    factory = row['after_state']['factory']
                    factory['acceptance_runtime']['actor_unit'] = 1
                    if mutation == 'lab_binding':
                        factory['entities']['utility:lab']['unit_number'] = 1
                        for receipt in factory['receipts'].values():
                            receipt['unit_number'] = 1
            rewrite_rows(tmp_path, manifest, index, prepare)
    if mutation == 'treatment':
        for index in range(2):
            rewrite_rows(tmp_path, manifest, index, lambda rows: [
                row['campaign_treatment'].update(nested={'settings': [1]}) for row in rows])
    def damage(rows):
        factory = rows[0]['after_state']['factory']
        if mutation == 'actor':
            factory['acceptance_runtime']['actor_unit'] = True
        elif mutation == 'speed':
            factory['acceptance_runtime']['speed'] = True
        elif mutation == 'lab_count':
            factory['force_entity_counts']['lab'] = True
        elif mutation == 'lab_binding':
            factory['receipts']['paid-lab-1']['unit_number'] = True
        elif mutation == 'receipt':
            factory['receipts']['paid-lab-1']['quantity'] = 1.0
        elif mutation == 'treatment':
            rows[0]['campaign_treatment']['nested']['settings'][0] = 1.0
        else:
            rows[0]['acceptance_configuration']['solid_routes'] = 1
    rewrite_rows(tmp_path, manifest, 1 if mutation != 'lab_binding' else 0,
                 (lambda rows: damage(rows)) if mutation != 'lab_binding' else
                 (lambda rows: damage(rows[1:])))
    with pytest.raises(ValueError, match=reason):
        analyze(tmp_path / 'manifest.json')


def test_owner_identity_type_drift(tmp_path):
    manifest = fixture(tmp_path)
    manifest['identity']['actor_unit'] = 1
    for chunk in manifest['chunks']:
        result = json.loads((tmp_path / chunk['owner_result']).read_text())
        result['identity'] = dict(manifest['identity'], actor_unit=True)
        chunk['owner_result_sha256'] = put(tmp_path, chunk['owner_result'], result)
    put(tmp_path, 'manifest.json', manifest)
    with pytest.raises(ValueError, match='Owner result identity or boundary mismatch'):
        analyze(tmp_path / 'manifest.json')


@pytest.mark.parametrize('change,reason', [
    (lambda cp: cp.update(stalled_decisions=False), 'Checkpoint identity or idle ownership failed'),
    (lambda cp: cp.update(last_tick=float(cp['last_tick'])), 'Checkpoint/gameplay tick boundary mismatch'),
    (lambda cp: cp.update(failures={'nested': [False]}), 'Failure history changed within chunk'),
])
def test_checkpoint_types(tmp_path, change, reason):
    manifest = fixture(tmp_path)
    if 'Failure history' in reason:
        before = json.loads((tmp_path / 'cp0.json').read_text())
        before['failures'] = {'nested': [0]}
        chunk = manifest['chunks'][0]
        chunk['before_sha256'] = put(tmp_path, 'cp0.json', before)
    rewrite_checkpoint(tmp_path, manifest, 1 if 'tick boundary' in reason else 0, change)
    with pytest.raises(ValueError, match=reason):
        analyze(tmp_path / 'manifest.json')


def test_reordered_objects_and_float_speed_accepted(tmp_path):
    manifest = fixture(tmp_path)
    def reorder(rows):
        for row in rows:
            row['acceptance_configuration'] = dict(reversed(list(row['acceptance_configuration'].items())))
            row['campaign_treatment'] = dict(reversed(list(row['campaign_treatment'].items())))
            row['after_state']['factory']['acceptance_runtime']['speed'] = 1.0
            receipts = row['after_state']['factory']['receipts']
            for key, receipt in receipts.items():
                receipts[key] = dict(reversed(list(receipt.items())))
    rewrite_rows(tmp_path, manifest, 1, reorder)
    report = analyze(tmp_path / 'manifest.json')
    assert report['native_acceptance_proven'] is False
    assert report['deployment_authorized'] is False
    assert 'native_paid_coal_and_downstream_rollup_required' in report['issues']
    assert 'owner_receipt_body_qualification_required' in report['issues']
