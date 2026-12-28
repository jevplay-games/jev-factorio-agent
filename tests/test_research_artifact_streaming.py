"""Artifact hashes are streamed from staged output, including optional exports."""
import hashlib
import json
from pathlib import Path
import sys
import types

import pytest

from jev_factorio.research_evaluation import evaluate_run
from jev_factorio.research_reports import TABLE_SCHEMAS, write_report
from test_research_evaluation import make_run


def fake_parquet(monkeypatch):
    """Exercise optional output discovery without requiring an optional package."""
    arrow = types.ModuleType("pyarrow")
    parquet = types.ModuleType("pyarrow.parquet")
    for name in ("string", "int64", "bool_", "float64"):
        setattr(arrow, name, lambda: None)
    arrow.schema = lambda columns: columns
    arrow.Table = types.SimpleNamespace(from_pylist=lambda rows, schema: rows)
    parquet.write_table = lambda rows, path, compression: path.write_bytes(b"PAR1" + bytes([len(rows) % 256]))
    arrow.parquet = parquet
    monkeypatch.setitem(sys.modules, "pyarrow", arrow)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", parquet)


def instrument_reads(monkeypatch, *, fail=False):
    original_open = Path.open
    reads = {}

    class CheckedReader:
        def __init__(self, stream, path):
            self.stream, self.path = stream, path

        def __enter__(self):
            self.stream.__enter__()
            return self

        def __exit__(self, *args):
            return self.stream.__exit__(*args)

        def read(self, size=-1):
            assert 0 < size <= 1024 * 1024, "artifact reads must be bounded"
            history = reads.setdefault(self.path.name, [])
            if fail and self.path.name == "events.jsonl" and len(history) == 1:
                raise OSError("injected mid-read failure")
            data = self.stream.read(size)
            history.append((size, len(data)))
            return data

    def checked_open(path, mode="r", *args, **kwargs):
        stream = original_open(path, mode, *args, **kwargs)
        if mode == "rb" and any(part.startswith(".research-report-") for part in path.parts):
            return CheckedReader(stream, path)
        return stream

    monkeypatch.setattr(Path, "open", checked_open)
    return reads


def evaluation_with_large_table(tmp_path):
    path, _, _ = make_run(tmp_path)
    before = {p.name: p.read_bytes() for p in path.iterdir()}
    evaluation = evaluate_run(path)
    # Keep the source evidence intact while exercising a large derived projection.
    evaluation.tables["events"][0]["event_type"] = "x" * (3 * 1024 * 1024 + 13)
    return path, before, evaluation


@pytest.mark.parametrize("parquet", [False, True])
def test_all_artifact_hashes_use_bounded_reads(tmp_path, monkeypatch, parquet):
    source, before, evaluation = evaluation_with_large_table(tmp_path)
    if parquet:
        fake_parquet(monkeypatch)
    reads = instrument_reads(monkeypatch)
    output = tmp_path / "report"
    write_report([evaluation], output, parquet=parquet)
    index = json.loads((output / "artifacts.json").read_text())
    files = sorted(p for p in output.rglob("*") if p.is_file() and p.name != "artifacts.json")
    expected = {p.relative_to(output).as_posix(): "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()
                for p in files}
    assert index == {"schema": "jev-factorio.artifacts.v1", "sha256": expected}
    assert list(index["sha256"]) == sorted(expected)
    assert set(reads) == {p.name for p in files}
    assert len(reads["events.jsonl"]) > 3
    assert 0 < reads["events.jsonl"][-2][1] < reads["events.jsonl"][-2][0]
    assert reads["events.jsonl"][-1][1] == 0
    assert reads["pairs.jsonl"] == [(reads["pairs.jsonl"][0][0], 0)]
    assert (output / "tables" / "pairs.jsonl").read_bytes() == b""
    assert json.loads((output / "table_schema.json").read_text())["tables"] == TABLE_SCHEMAS
    assert {p.name: p.read_bytes() for p in source.iterdir()} == before
    if parquet:
        assert len([p for p in files if p.suffix == ".parquet"]) == len(TABLE_SCHEMAS)


def test_mid_read_failure_cleans_staging_and_preserves_evidence(tmp_path, monkeypatch):
    source, before, evaluation = evaluation_with_large_table(tmp_path)
    reads = instrument_reads(monkeypatch, fail=True)
    output = tmp_path / "report"
    with pytest.raises(OSError, match="injected mid-read failure"):
        write_report([evaluation], output)
    assert len(reads["events.jsonl"]) == 1 and reads["events.jsonl"][0][1] > 0
    assert not output.exists()
    assert not list(tmp_path.glob(".research-report-*"))
    assert {p.name: p.read_bytes() for p in source.iterdir()} == before
