"""Research input identity and bounded reads during planner reconciliation."""

import builtins
import json
from pathlib import Path
import tempfile

import pytest

from jev_factorio import planner_fault_recovery as recovery
from jev_factorio import research_log
from test_planner_fault_recovery import incident as incident, pytestmark as pytestmark


def _evidence(paths):
    checkpoint, research, terminal, console = paths
    return {path: path.read_bytes() for path in (
        checkpoint, terminal, console, research / 'manifest.json',
        research / 'events.jsonl', research / 'integrity.json',
    )}


def _replace_second_open(monkeypatch, source, replacement):
    saved = source.with_name('saved-events.jsonl')
    reads = []

    def wrap(open_stream):
        def open_events(path, *args, **kwargs):
            if not isinstance(path, (Path, str)) or Path(path) != source:
                return open_stream(path, *args, **kwargs)
            reads.append(path)
            if len(reads) != 2:
                return open_stream(path, *args, **kwargs)
            # The descriptor sees the replacement after the pinned path is restored.
            source.replace(saved)
            try:
                replacement.replace(source)
                try:
                    return open_stream(path, *args, **kwargs)
                finally:
                    source.replace(replacement)
            finally:
                saved.replace(source)
        return open_events

    monkeypatch.setattr(Path, 'open', wrap(Path.open))
    monkeypatch.setattr(builtins, 'open', wrap(builtins.open))
    return reads


@pytest.mark.parametrize('incident', ['dispatch'], indirect=True)
def test_temporary_source_replacement_cannot_hide_pinned_dispatch(incident, tmp_path, monkeypatch):
    paths, options, _ = incident
    before = _evidence(paths)
    events = paths[1] / 'events.jsonl'
    replacement = tmp_path / 'replacement.jsonl'
    replacement.write_bytes(b''.join(
        line for line in before[events].splitlines(keepends=True)
        if json.loads(line)['event_type'] != 'dispatch'
    ))

    with monkeypatch.context() as patch:
        _replace_second_open(patch, events, replacement)
        with pytest.raises(ValueError, match='pre-selection failure'):
            recovery.prepare(*paths, **options)

    assert _evidence(paths) == before


def test_final_source_recheck_refuses_replacement_and_restored_evidence_proposes(
    incident, tmp_path, monkeypatch,
):
    paths, options, _ = incident
    before = _evidence(paths)
    events = paths[1] / 'events.jsonl'
    replacement = tmp_path / 'replacement.jsonl'
    replacement.write_bytes(before[events].replace(
        options['pins']['final_event_hash'].encode(), b'sha256:' + b'0' * 64,
    ))
    assert replacement.read_bytes() != before[events]

    with monkeypatch.context() as patch:
        reads = _replace_second_open(patch, events, replacement)
        with pytest.raises(ValueError, match='changed during preparation'):
            recovery.prepare(*paths, **options)
        assert len(reads) == 2

    proposal = recovery.prepare(*paths, **options)
    assert proposal.status == 'blocked'
    assert proposal.planner_fault_recovery['final_event_hash'] == options['pins']['final_event_hash']
    assert _evidence(paths) == before


@pytest.mark.parametrize('damage', ['oversized', 'torn', 'invalid_hash'])
def test_invalid_capture_leaves_inputs_intact_and_cleans_temporary_resources(
    incident, tmp_path, monkeypatch, damage,
):
    paths, options, _ = incident
    events = paths[1] / 'events.jsonl'
    original = events.read_bytes()
    if damage == 'oversized':
        _, _, tail = original.partition(b'\n')
        events.write_bytes(b'x' * research_log.MAX_RECORD_BYTES + b'\n' + tail)
    elif damage == 'torn':
        assert original.endswith(b'\n')
        events.write_bytes(original[:-1])
    else:
        events.write_bytes(original.replace(
            options['pins']['final_event_hash'].encode(), b'sha256:' + b'0' * 64,
        ))
    before = _evidence(paths)
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(scratch))
    source_streams = []
    capture_streams = []

    def track(open_stream):
        def track_open(path, *args, **kwargs):
            stream = open_stream(path, *args, **kwargs)
            if isinstance(path, (Path, str)):
                if Path(path) == events:
                    source_streams.append(stream)
                elif Path(path).is_relative_to(scratch):
                    capture_streams.append(stream)
            return stream
        return track_open

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'open', track(Path.open))
        patch.setattr(builtins, 'open', track(builtins.open))
        with pytest.raises(ValueError):
            recovery.prepare(*paths, **options)

    assert source_streams and capture_streams
    assert all(stream.closed for stream in source_streams + capture_streams)
    assert list(scratch.iterdir()) == []
    assert _evidence(paths) == before


def test_event_budget_applies_before_capture_verification(incident, monkeypatch):
    paths, options, _ = incident
    before = _evidence(paths)
    monkeypatch.setattr(recovery, '_MAX_RESEARCH_EVENTS', 3)

    def unexpected_verify(*args, **kwargs):
        pytest.fail('capture exceeding the event budget reached verification')

    monkeypatch.setattr(research_log, 'verify_run', unexpected_verify)
    with pytest.raises(ValueError, match='budget'):
        recovery.prepare(*paths, **options)
    assert _evidence(paths) == before


def test_reconciliation_refuses_unsealed_research(incident):
    paths, options, _ = incident
    (paths[1] / 'integrity.json').unlink()
    with pytest.raises(ValueError, match='unsealed'):
        recovery.prepare(*paths, **options)
