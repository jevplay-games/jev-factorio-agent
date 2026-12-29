import io
import json
import sys

import pytest

from jev_factorio import evaluation
from jev_factorio import main
from jev_factorio.backends.mock import MockBackend
from jev_factorio.wait_record_codec import Encoder, encode_line, persistent_wait
from test_wait_evaluation_equivalence import _capture


class GuardedStream(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.read_sizes = []

    def readline(self, size=-1):
        self.read_sizes.append(size)
        assert size > 0
        return super().readline(size)


def test_each_format_probe_read_is_sized_and_bounded(monkeypatch, tmp_path):
    path = tmp_path / "probe.jsonl"
    path.touch()
    stream = GuardedStream(b" \n\t\n{\"controller\":\"hierarchical\"}\n")
    monkeypatch.setattr(evaluation.Path, "open", lambda *a, **k: stream)

    assert evaluation._is_research(path) is False
    assert stream.read_sizes == [evaluation._FORMAT_PROBE_MAX_LINE_BYTES + 1] * 3


@pytest.mark.parametrize("entry", ["summarize", "cli"])
def test_oversized_first_record_is_rejected_without_unbounded_parse(monkeypatch, tmp_path, capsys, entry):
    from jev_factorio.research_events import MAX_LINE_BYTES

    path = tmp_path / "oversized.jsonl"
    path.write_bytes(b"{" + b" " * MAX_LINE_BYTES + b"}\n")
    if entry == "summarize":
        with pytest.raises(ValueError, match="Oversized evaluation log record"):
            evaluation.summarize(path)
    else:
        with pytest.raises(SystemExit) as exc:
            evaluation.cli([str(path)])
        assert exc.value.code == 2
        assert "Oversized evaluation log record" in capsys.readouterr().err


def test_oversized_leading_blank_is_rejected_by_bounded_probe(monkeypatch, tmp_path):
    from jev_factorio.research_events import MAX_LINE_BYTES

    path = tmp_path / "oversized-blank.jsonl"
    path.write_bytes(b" " * (MAX_LINE_BYTES + 1) + b"\n{}\n")
    stream = GuardedStream(path.read_bytes())
    monkeypatch.setattr(evaluation.Path, "open", lambda *a, **k: stream)

    with pytest.raises(ValueError, match="Oversized evaluation log record"):
        evaluation._is_research(path)
    assert stream.read_sizes == [evaluation._FORMAT_PROBE_MAX_LINE_BYTES + 1]


def test_leading_blanks_and_compact_gameplay_use_full_row_anchor(tmp_path, capsys):
    rows = _capture("continuous")
    path = tmp_path / "compact.jsonl"
    encoder = Encoder("gameplay")
    with path.open("wb") as stream:
        stream.write(b" \n\t\n")
        for current in rows:
            prepared = encoder.prepare(current, wait=persistent_wait(current, "gameplay"))
            line = encode_line(prepared)
            stream.write(line)
            encoder.commit(prepared, len(line))

    physical = [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]
    assert "_jev_lossless_wait_record" not in physical[0]
    assert any("_jev_lossless_wait_record" in line for line in physical[1:])
    expected = evaluation.summarize(path)
    assert expected["records"] == len(rows)
    assert evaluation.cli([str(path)]) is None
    assert json.loads(capsys.readouterr().out) == [expected]


def test_ordinary_event_input_routes_through_summarize_and_cli(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    run = tmp_path / "run"
    monkeypatch.setattr(main, "make_backend", lambda *a, **k: MockBackend())
    monkeypatch.setattr(sys, "argv", ["jev-factorio", "--backend", "mock", "--steps", "0",
                                       "--run-dir", str(run)])
    main.cli()

    event_log = run / "events.jsonl"
    manifest = run / "manifest.json"
    expected = evaluation.summarize(event_log, manifest_path=manifest)
    assert expected["events"] > 0
    assert evaluation.cli(["--manifest", str(manifest), str(event_log)]) is None
    assert json.loads(capsys.readouterr().out)["runs"] == [expected]
