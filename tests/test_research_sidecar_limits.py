"""Bound source sidecar reads before and after offline verification."""
import hashlib
import json
from pathlib import Path

import pytest

from jev_factorio import research_events as ev, research_log as log


def make_run(root, kind):
    path = root / "run"
    if kind == "proposed":
        path.mkdir()
        manifest = {"schema_version": 1, "run_id": "r", "session_id": "s",
                    "controller": "c", "policy": "p", "target": "t", "backend": "mock",
                    "git": {"commit": "a" * 40, "dirty": False}, "world": {}}
        event = {"schema": ev.EVENT_SCHEMA, "sequence": 1, "run_id": "r",
                 "segment_id": "s", "event_type": "run_started",
                 "time": {"utc": "2026-01-01T00:00:00Z", "monotonic_ns": 0},
                 "correlation": {}, "payload": {"manifest_sha256": ev.digest(manifest)},
                 "prev_hash": None}
        event["event_hash"] = ev.digest(event)
        (path / "manifest.json").write_bytes(json.dumps(manifest).encode())
        (path / "events.jsonl").write_bytes(json.dumps(event).encode() + b"\n")
    else:
        writer = log.ResearchLog(path, log.RunConfiguration(
            backend="mock", controller="flat", policy="jev", target="bootstrap_mining",
            mock_model=True), environ={})
        if kind == "core":
            writer.finish("returned")
        writer.close()
    return path


def instrument(monkeypatch, path, grow=None):
    original = Path.open
    reads = []
    opens = {}

    class Tracked:
        def __init__(self, stream, name):
            self.stream, self.name = stream, name

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def read(self, size=-1):
            reads.append((self.name, size))
            return self.stream.read(size)

        def __getattr__(self, name):
            return getattr(self.stream, name)

    def open_file(file, mode="r", *args, **kwargs):
        if file.parent == path and file.name in {"manifest.json", "integrity.json"} and mode == "rb":
            opens[file.name] = opens.get(file.name, 0) + 1
            if grow == file.name and opens[file.name] == 2:
                with original(file, "ab") as out:
                    out.write(b" ")
            return Tracked(original(file, mode, *args, **kwargs), file.name)
        return original(file, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    return reads


def snapshot(path):
    return {p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}


@pytest.mark.parametrize("kind", ["proposed", "core", "incomplete"])
def test_clean_runs_use_bounded_sidecar_reads(tmp_path, monkeypatch, kind):
    path = make_run(tmp_path, kind)
    before = snapshot(path)
    reads = instrument(monkeypatch, path)
    result = ev.read_run(path)
    assert result.integrity["complete"] is (kind == "core")
    assert result.integrity["manifest_file_sha256"] == "sha256:" + hashlib.sha256(before["manifest.json"]).hexdigest()
    assert reads.count(("manifest.json", ev.MAX_LINE_BYTES + 1)) >= 1
    assert all(0 < size <= ev.MAX_LINE_BYTES + 1 for _, size in reads)
    if kind == "core":
        assert reads.count(("integrity.json", log.MAX_RECORD_BYTES + 1)) == 2
    assert snapshot(path) == before


@pytest.mark.parametrize("kind,sidecar", [("proposed", "manifest.json"), ("core", "manifest.json"), ("core", "integrity.json")])
@pytest.mark.parametrize("over", [False, True])
def test_exact_boundary_and_one_byte_over(tmp_path, monkeypatch, kind, sidecar, over):
    path = make_run(tmp_path, kind)
    file = path / sidecar
    # The core verifier is separately exercised by clean runs; isolate sidecar limits
    # here because its canonical format forbids whitespace padding.
    if kind == "core":
        verified = log.verify_run(path)
        monkeypatch.setattr(log, "verify_run", lambda *args, **kwargs: verified)
    limit = max(len(file.read_bytes()), len((path / "manifest.json").read_bytes()),
                len((path / "integrity.json").read_bytes()) if kind == "core" else 0,
                max(map(len, (path / "events.jsonl").read_bytes().splitlines(keepends=True)))) + 20
    file.write_bytes(file.read_bytes() + b" " * (limit - file.stat().st_size + int(over)))
    before = snapshot(path)
    monkeypatch.setattr(ev, "MAX_LINE_BYTES", limit if kind == "proposed" else limit + 100)
    monkeypatch.setattr(log, "MAX_RECORD_BYTES", limit)
    reads = instrument(monkeypatch, path)
    if over:
        with pytest.raises(ev.EvidenceError):
            ev.read_run(path)
    else:
        assert ev.read_run(path).integrity["valid"]
    assert all(0 < size <= ev.MAX_LINE_BYTES + 1 for _, size in reads)
    assert snapshot(path) == before


@pytest.mark.parametrize("kind,sidecar", [("proposed", "manifest.json"), ("core", "manifest.json"), ("core", "integrity.json")])
def test_growth_between_checks_fails_closed(tmp_path, monkeypatch, kind, sidecar):
    path = make_run(tmp_path, kind)
    file = path / sidecar
    if kind == "core":
        verified = log.verify_run(path)
        monkeypatch.setattr(log, "verify_run", lambda *args, **kwargs: verified)
    limit = max(max(len(p.read_bytes()) for p in path.iterdir() if p.name != "events.jsonl"),
                max(map(len, (path / "events.jsonl").read_bytes().splitlines(keepends=True)))) + 16
    file.write_bytes(file.read_bytes() + b" " * (limit - file.stat().st_size))
    before = snapshot(path)
    monkeypatch.setattr(ev, "MAX_LINE_BYTES", limit if kind == "proposed" else limit + 100)
    monkeypatch.setattr(log, "MAX_RECORD_BYTES", limit)
    reads = instrument(monkeypatch, path, sidecar)
    with pytest.raises(ev.EvidenceError):
        ev.read_run(path)
    assert all(0 < size <= ev.MAX_LINE_BYTES + 1 for _, size in reads)
    assert sum(name == sidecar for name, _ in reads) == 2
    after = snapshot(path)
    assert after[sidecar] == before[sidecar] + b" "
    assert all(after[name] == data for name, data in before.items() if name != sidecar)


def test_manifest_ceiling_applies_before_format_detection(tmp_path, monkeypatch):
    path = make_run(tmp_path, "core")
    data = (path / "manifest.json").read_bytes()
    monkeypatch.setattr(ev, "MAX_LINE_BYTES", len(data) - 1)
    reads = instrument(monkeypatch, path)
    with pytest.raises(ev.EvidenceError, match="size limit"):
        ev.read_run(path)
    assert reads == [("manifest.json", len(data))]


@pytest.mark.parametrize("appears", [False, True])
def test_seal_presence_change_is_rejected(tmp_path, monkeypatch, appears):
    path = make_run(tmp_path, "incomplete" if appears else "core")
    seal = path / "integrity.json"
    original = log.verify_run

    def verify_then_change(*args, **kwargs):
        result = original(*args, **kwargs)
        if appears:
            seal.write_bytes(b"{}")
        else:
            seal.unlink()
        return result

    monkeypatch.setattr(log, "verify_run", verify_then_change)
    with pytest.raises(ev.EvidenceError, match="changed during evaluation"):
        ev.read_run(path)
