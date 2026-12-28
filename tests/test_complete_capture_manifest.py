"""Manifest provenance remains validated even when checksums are regenerated."""
import hashlib
import json
import shutil

import pytest

from jev_factorio.acceptance_io import canonical
from jev_factorio import complete_capture
from test_complete_capture import test_complete_capture_v2_admission_roundtrip as seed


@pytest.fixture(scope='module')
def source(tmp_path_factory):
    root = tmp_path_factory.mktemp('complete-manifest')
    seed(root)
    return root


def rewrite(directory, manifest):
    (directory / 'capture-manifest.json').write_bytes(canonical(manifest))
    (directory / 'SHA256SUMS').write_text(''.join(
        hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name + '\n'
        for path in sorted(directory.iterdir()) if path.name != 'SHA256SUMS'))


@pytest.mark.parametrize('field', [
    'source_gameplay_sha256', 'source_initial_checkpoint_sha256',
    'source_final_checkpoint_sha256', 'source_trial_sha256', 'source_preflight_sha256',
])
@pytest.mark.parametrize('value', [None, '', 'G' * 64, 'A' * 64, '0' * 63])
def test_rejects_missing_or_malformed_source_hash(tmp_path, source, field, value):
    directory = tmp_path / 'capture'
    shutil.copytree(source / 'capture', directory)
    manifest = json.loads((directory / 'capture-manifest.json').read_bytes())
    if value is None:
        del manifest[field]
    else:
        manifest[field] = value
    rewrite(directory, manifest)
    with pytest.raises(ValueError):
        complete_capture.verify(directory)


@pytest.mark.parametrize('field,value', [
    ('source_save', None), ('source_save', []), ('source_save', 'bad'),
    ('source_save', {}), ('source_save', {'sha256': '0' * 64, 'bytes': True}),
    ('source_save', {'sha256': '0' * 64, 'bytes': 1.5}),
    ('source_save', {'sha256': '0' * 64, 'bytes': 0}),
    ('source_save', {'sha256': 'bad', 'bytes': 1}),
    ('records', True), ('records', 1.0), ('records', 0),
    ('decompressed_bytes', True), ('decompressed_bytes', 1.0),
    ('projection_omissions', []), ('projection_omissions', None),
    ('projection_omissions', {'top:extra': True}),
    ('projection_omissions', {'top:extra': 1.5}),
    ('projection_omissions', {'top:extra': -1}),
    ('capture_complete', 1), ('deployment_authorized', 0),
    ('native_acceptance', 'accepted'), ('unexpected', 1),
])
def test_rejects_invalid_manifest_field(tmp_path, source, field, value):
    directory = tmp_path / 'capture'
    shutil.copytree(source / 'capture', directory)
    manifest = json.loads((directory / 'capture-manifest.json').read_bytes())
    if field == 'source_save' and isinstance(value, dict) and value.get('sha256') == '0' * 64:
        value = {**value, 'sha256': manifest['source_save']['sha256']}
    manifest[field] = value
    rewrite(directory, manifest)
    with pytest.raises(ValueError):
        complete_capture.verify(directory)


def test_nonzero_omissions_are_readable(tmp_path, source):
    directory = tmp_path / 'capture'
    shutil.copytree(source / 'capture', directory)
    manifest = json.loads((directory / 'capture-manifest.json').read_bytes())
    manifest['projection_omissions'] = {'top:extra': 3, 'factory:other': 0}
    rewrite(directory, manifest)
    assert complete_capture.verify(directory)['manifest'] == manifest


def test_capture_validates_manifest_before_publication(tmp_path, source, monkeypatch):
    for name in ('trial.json', 'initial.json', 'final.json', 'save.zip', 'preflight.json', 'gameplay.jsonl'):
        shutil.copy(source / name, tmp_path / name)
    monkeypatch.setattr(complete_capture, 'hash_file', lambda path: {
        'sha256': json.loads((tmp_path / 'trial.json').read_bytes())['initial_save_sha256'],
        'bytes': True})
    output = tmp_path / 'invalid-capture'
    with pytest.raises(ValueError):
        complete_capture.capture(gameplay=tmp_path / 'gameplay.jsonl',
            trial_path=tmp_path / 'trial.json', initial_checkpoint=tmp_path / 'initial.json',
            final_checkpoint=tmp_path / 'final.json', save=tmp_path / 'save.zip',
            preflight_path=tmp_path / 'preflight.json', output=output)
    assert not output.exists()
