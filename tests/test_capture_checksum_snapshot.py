"""The v1 bundle identity must name the checksum bytes that were verified."""
import os

import pytest

from jev_factorio import acceptance_capture
from jev_factorio.acceptance_io import sha256
from test_native_acceptance import source_files


@pytest.fixture
def bundle(tmp_path):
    args, _ = source_files(tmp_path / 'inputs', span=1800)
    acceptance_capture.capture(**args, environ={})
    return args['output']


def replace_during_member_read(monkeypatch, bundle, replacement):
    original_read = acceptance_capture.stable_read
    marker = bundle / 'SHA256SUMS'
    triggered = False

    def read(path, *args, **kwargs):
        nonlocal triggered
        value = original_read(path, *args, **kwargs)
        if path.parent == bundle and path.name != 'SHA256SUMS' and not triggered:
            triggered = True
            if replacement is None:
                marker.unlink()
            else:
                temporary = bundle.parent / 'replacement'
                temporary.write_bytes(replacement)
                os.replace(temporary, marker)
        return value

    monkeypatch.setattr(acceptance_capture, 'stable_read', read)


def test_changed_checksum_file_is_rejected(bundle, monkeypatch):
    original = (bundle / 'SHA256SUMS').read_bytes()
    replacement = b''.join(reversed(original.splitlines(keepends=True)))
    assert replacement != original
    replace_during_member_read(monkeypatch, bundle, replacement)
    with pytest.raises(ValueError, match='checksum.*changed'):
        acceptance_capture.verify(bundle)


def test_missing_completion_marker_is_rejected(bundle, monkeypatch):
    replace_during_member_read(monkeypatch, bundle, None)
    with pytest.raises((ValueError, OSError)):
        acceptance_capture.verify(bundle)


def test_unchanged_checksum_content_keeps_original_identity(bundle, monkeypatch):
    original = (bundle / 'SHA256SUMS').read_bytes()
    replace_during_member_read(monkeypatch, bundle, original)
    assert acceptance_capture.verify(bundle)['bundle_sha256'] == sha256(original)


def test_valid_bundle_identity_uses_exact_checksum_bytes(bundle):
    marker = bundle / 'SHA256SUMS'
    original = marker.read_bytes().rstrip(b'\n')
    marker.write_bytes(original)
    assert acceptance_capture.verify(bundle)['bundle_sha256'] == sha256(original)


@pytest.mark.parametrize('failure', ['member', 'coverage', 'malformed'])
def test_checksum_failures_remain_rejected(bundle, failure):
    marker = bundle / 'SHA256SUMS'
    if failure == 'member':
        with (bundle / 'trial.json').open('ab') as stream:
            stream.write(b'tampered')
    elif failure == 'coverage':
        marker.write_bytes(b''.join(marker.read_bytes().splitlines(keepends=True)[1:]))
    else:
        marker.write_bytes(marker.read_bytes() + b'invalid\n')
    with pytest.raises(ValueError):
        acceptance_capture.verify(bundle)
