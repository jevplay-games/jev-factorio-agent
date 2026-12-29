"""Publication interruptions leave either an unverifiable or a verified bundle."""
import json
import os
from pathlib import Path

import pytest

from jev_factorio import acceptance_capture, complete_capture
from test_complete_capture import seed_complete_trial
from test_native_acceptance import source_files


class PublicationInterrupted(Exception):
    pass


@pytest.fixture(params=[acceptance_capture, complete_capture], ids=['acceptance', 'complete'])
def exporter(request, tmp_path):
    module = request.param
    if module is acceptance_capture:
        args, _ = source_files(tmp_path / 'inputs', span=1800)
    else:
        source = tmp_path / 'inputs'
        source.mkdir()
        seed_complete_trial(source)
        args = {
            'gameplay': source / 'gameplay.jsonl',
            'trial_path': source / 'trial.json',
            'initial_checkpoint': source / 'initial.json',
            'final_checkpoint': source / 'final.json',
            'save': source / 'save.zip',
            'preflight_path': source / 'preflight.json',
        }
    args.update(output=tmp_path / 'interrupted', environ={})
    return module, args


def snapshot(directory):
    return {path.name: path.read_bytes() for path in directory.iterdir()}


def test_all_files_are_prepared_in_capture_directory(exporter, monkeypatch):
    module, args = exporter
    output = args['output']
    original_open = os.open
    directories = []

    def record_open(path, flags, *args, **kwargs):
        if flags & os.O_TMPFILE == os.O_TMPFILE:
            directories.append(Path(path))
        return original_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, 'open', record_open)
    module.capture(**args)
    assert directories == [output.resolve()] * (len(module.FILES) + 1)
    module.verify(output)


@pytest.mark.parametrize('boundary', ['payload', 'manifest', 'before_marker', 'after_marker'])
def test_interrupted_publication_and_fresh_export(exporter, tmp_path, monkeypatch, boundary):
    module, args = exporter
    output = args['output']
    original_write = module.write_new
    published = []

    def interrupt(path, data):
        if boundary == 'before_marker' and path.name == 'SHA256SUMS':
            raise PublicationInterrupted
        original_write(path, data)
        published.append(path.name)
        if ((boundary == 'payload' and path.name == 'initial-checkpoint.json')
                or (boundary == 'manifest' and path.name == 'capture-manifest.json')
                or (boundary == 'after_marker' and path.name == 'SHA256SUMS')):
            raise PublicationInterrupted

    with monkeypatch.context() as patch:
        patch.setattr(module, 'write_new', interrupt)
        with pytest.raises(PublicationInterrupted):
            module.capture(**args)

    existing = snapshot(output)
    assert set(existing) == set(published)
    assert published[:3] == ['trial.json', 'preflight.json', 'initial-checkpoint.json']
    if boundary == 'payload':
        assert len(published) == 3
    else:
        assert published[-1] == ('SHA256SUMS' if boundary == 'after_marker'
                                 else 'capture-manifest.json')
        assert json.loads(existing['capture-manifest.json'])['capture_complete'] is True

    if boundary == 'after_marker':
        module.verify(output)
    else:
        assert 'SHA256SUMS' not in existing
        with pytest.raises((ValueError, OSError)):
            module.verify(output)

    with pytest.raises(ValueError, match='destination already exists'):
        module.capture(**args)
    assert snapshot(output) == existing

    fresh = tmp_path / 'fresh'
    module.capture(**{**args, 'output': fresh})
    module.verify(fresh)
    fresh_files = snapshot(fresh)
    assert all(fresh_files[name] == content for name, content in existing.items())
