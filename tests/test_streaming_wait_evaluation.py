import copy
import json
import weakref

import pytest

from attempt_helpers import ReceiptBackend, controller, install_plan
from jev_factorio import evaluation, wait_record_codec as codec
from test_wait_record_codec import gameplay


def write_compact(path, rows):
    encoder = codec.Encoder("gameplay")
    lines = []
    for row in rows:
        prepared = encoder.prepare(row, wait=True)
        line = codec.encode_line(prepared)
        encoder.commit(prepared, len(line))
        lines.append(line)
    path.write_bytes(b"".join(lines))
    return lines


@pytest.mark.parametrize(("version", "background", "message"), [
    (True, None, "Unsupported evaluation schema"),
    (1.0, None, "Unsupported evaluation schema"),
    (1, {}, "unsupported background attempt"),
])
def test_schema_validation_precedes_legacy_action_count(tmp_path, capsys, version, background, message):
    row = gameplay(1)
    row.update(schema_version=version, verified=True, action=[], background_attempt=background)
    path = tmp_path / "invalid-schema.jsonl"
    path.write_text(json.dumps(row) + "\n")

    with pytest.raises(ValueError, match=message):
        evaluation.summarize(path)
    with pytest.raises(SystemExit) as exc:
        evaluation.cli([str(path)])
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(("fields", "expected"), [
    ({}, 1), ({"action": None}, 1), ({"action": 42}, 1),
    ({"action": "observe"}, 0), ({"action": "verify"}, 0), ({"action": "idle"}, 0),
])
def test_verified_legacy_action_count(tmp_path, capsys, fields, expected):
    row = gameplay(1)
    del row["action"]
    row.update(schema_version=1, verified=True, **fields)
    path = tmp_path / "verified.jsonl"
    path.write_text(json.dumps(row) + "\n")

    summary = evaluation.summarize(path)
    assert summary["legacy_verified_action_records"] == expected
    evaluation.cli([str(path)])
    assert json.loads(capsys.readouterr().out) == [summary]


@pytest.mark.parametrize("field", ["session_id", "world_kind", "target", "policy", "requested_model"])
@pytest.mark.parametrize("invalid", [["mock"], {"kind": "mock"}])
@pytest.mark.parametrize("late", [False, True])
def test_invalid_identity_is_rejected_by_readers_and_cli(tmp_path, capsys, field, invalid, late):
    row = gameplay(1)
    row.update(world_kind="mock", requested_model="mock", attempt=None, attempt_outcomes=[])
    malformed = copy.deepcopy(row)
    malformed[field] = invalid
    rows = [row, malformed] if late else [malformed]
    path = tmp_path / "invalid.jsonl"
    path.write_text("".join(json.dumps(item) + "\n" for item in rows))

    for reader in (evaluation.read_records, evaluation.summarize):
        with pytest.raises(ValueError, match="identity"):
            reader(path)
    with pytest.raises(SystemExit) as exc:
        evaluation.cli([str(path)])
    assert exc.value.code == 2
    assert "identity" in capsys.readouterr().err


def test_compact_summary_cli_and_row_lifetimes(monkeypatch, tmp_path, capsys):
    backend = ReceiptBackend()
    install_plan(monkeypatch, backend)
    actual = controller(tmp_path, backend).step()
    row = gameplay(1)
    row.update(attempt=None, attempt_outcomes=actual["attempt_outcomes"],
               requested_model="mock", model_call=True, usage={"input_tokens": 3},
               resolved_model="z")
    row["state"]["factory"]["produced"] = {"iron": 4}
    row["after_state"]["factory"]["produced"] = {"iron": 4}
    rows = []
    for i in range(30):
        item = copy.deepcopy(row)
        item["state"]["tick"] = item["after_state"]["tick"] = i
        item["model_call"] = i % 2 == 0
        item["after_state"]["factory"]["produced"]["iron"] = 4 + i
        item["state"]["factory"]["produced"]["iron"] = 4 + max(0, i - 1)
        rows.append(item)
    path = tmp_path / "compact.jsonl"
    lines = write_compact(path, rows)
    assert sum(codec.MARKER in json.loads(line) for line in lines) > 20
    assert sum(codec.MARKER not in json.loads(line) for line in lines) >= 2
    assert evaluation.read_records(path) == rows

    class Tracked(dict):
        pass

    original = codec.iter_stream
    refs = []

    def tracked(*args, **kwargs):
        for record in original(*args, **kwargs):
            wrapped = Tracked(record)
            refs.append(weakref.ref(wrapped))
            assert sum(ref() is not None for ref in refs) <= 3
            yield wrapped

    monkeypatch.setattr(codec, "iter_stream", tracked)
    summary = evaluation.summarize(path)
    assert summary["records"] == 30
    assert summary["model_calls"] == 15
    assert summary["input_tokens"] == 45
    assert summary["identified_attempts"] == 1
    assert summary["verified_actions"] == 1
    assert summary["observed_production_delta"] == {"iron": 29}
    assert summary["models"] == ["z"]
    capsys.readouterr()
    evaluation.cli([str(path)])
    assert json.loads(capsys.readouterr().out) == [summary]
    assert all(ref() is None for ref in refs)


def test_missing_or_decreasing_counters_still_validate_later_rows(tmp_path):
    first = gameplay(1)
    first.update(attempt=None, attempt_outcomes=[])
    first["state"]["factory"]["produced"] = {"iron": 5}
    first["after_state"]["factory"]["produced"] = {"iron": 4}
    missing = copy.deepcopy(first)
    missing["state"]["factory"].pop("produced")
    path = tmp_path / "missing.jsonl"
    write_compact(path, [first, missing])
    assert evaluation.summarize(path)["observed_production_delta"] is None
    corrupt = copy.deepcopy(first)
    corrupt["after_state"]["factory"]["produced"] = {"iron": True}
    write_compact(path, [first, missing, corrupt])
    with pytest.raises(ValueError, match="Invalid production counter"):
        evaluation.summarize(path)


def test_late_corruption_and_identity_conflicts_fail(monkeypatch, tmp_path, capsys):
    backend = ReceiptBackend()
    install_plan(monkeypatch, backend)
    actual = controller(tmp_path, backend).step()
    row = gameplay(1)
    row.update(attempt=None, attempt_outcomes=actual["attempt_outcomes"])
    path = tmp_path / "bad.jsonl"
    conflict = copy.deepcopy(row)
    conflict["attempt_outcomes"][0]["plan_id"] += "-different"
    write_compact(path, [row] * 15 + [conflict])
    with pytest.raises(ValueError, match="Conflicting attempt identity"):
        evaluation.summarize(path)
    changed = copy.deepcopy(row)
    changed["requested_model"] = "other"
    write_compact(path, [row] * 15 + [changed])
    with pytest.raises(ValueError, match="mix"):
        evaluation.summarize(path)
    lines = write_compact(path, [row] * 16)
    bad = json.loads(lines[-1])
    assert codec.MARKER in bad
    bad[codec.MARKER]["record_sha256"] = "0" * 64
    path.write_bytes(b"".join(lines[:-1]) + json.dumps(bad).encode() + b"\n")
    with pytest.raises(ValueError, match="line 16"):
        evaluation.summarize(path)
    with pytest.raises(SystemExit) as exc:
        evaluation.cli([str(path)])
    assert exc.value.code == 2
    assert "line 16" in capsys.readouterr().err


@pytest.mark.parametrize(("fields", "message"), [
    ({"verified": True, "action": []}, "action"),
    ({"verified": True, "action": {}}, "action"),
    ({"after_state": None}, "after_state"),
    ({"model_call": True, "usage": ["invalid"]}, "usage"),
    ({"model_call": True, "usage": {"input_tokens": None}}, "input_tokens"),
    ({"model_call": True, "usage": {"input_tokens": "3"}}, "input_tokens"),
    ({"model_call": True, "resolved_model": ["mock"]}, "resolved_model"),
    ({"model_call": True, "resolved_model": {"id": 42}}, "resolved_model"),
])
def test_malformed_first_row_is_a_controlled_error(tmp_path, capsys, fields, message):
    first = dict(gameplay(1), schema_version=1, **fields)
    second = dict(gameplay(2), schema_version=3)
    if first["model_call"]:
        second = dict(gameplay(2, session="other"), schema_version=1)
    path = tmp_path / "invalid.jsonl"
    path.write_text(json.dumps(first) + "\n" + json.dumps(second) + "\n")

    with pytest.raises(ValueError, match=message):
        evaluation.summarize(path)
    with pytest.raises(SystemExit) as exc:
        evaluation.cli([str(path)])
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize(("models", "expected"), [
    ([42], [42]), ([42, 2.5, 42], [2.5, 42]),
])
def test_numeric_resolved_models(tmp_path, capsys, models, expected):
    rows = [dict(gameplay(i), schema_version=1, model_call=True,
                 resolved_model=model, usage={"input_tokens": 3})
            for i, model in enumerate(models)]
    path = tmp_path / "models.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    summary = evaluation.summarize(path)
    assert summary["models"] == expected
    assert summary["input_tokens"] == 3 * len(rows)
    evaluation.cli([str(path)])
    assert json.loads(capsys.readouterr().out) == [summary]


def test_incomparable_resolved_models_are_a_controlled_error(tmp_path, capsys):
    rows = [dict(gameplay(i), schema_version=1, model_call=True, resolved_model=model)
            for i, model in enumerate([42, "mock"])]
    path = tmp_path / "mixed-models.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    with pytest.raises(ValueError, match="resolved_model"):
        evaluation.summarize(path)
    with pytest.raises(SystemExit) as exc:
        evaluation.cli([str(path)])
    assert exc.value.code == 2
    assert "resolved_model" in capsys.readouterr().err


@pytest.mark.parametrize(("usage", "model"), [
    (None, None), ({}, ""), ([], None), (None, False), (False, []), (0, {}), ("", 0),
])
def test_missing_usage_preserves_known_tokens(tmp_path, capsys, usage, model):
    rows = [
        dict(gameplay(0), schema_version=1, model_call=True,
             usage={"input_tokens": 3}, resolved_model="known"),
        dict(gameplay(1), schema_version=1, model_call=True, usage=usage, resolved_model=model),
    ]
    path = tmp_path / "partial.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    summary = evaluation.summarize(path)
    assert summary["input_tokens"] == 3
    assert summary["token_usage_complete"] is False
    assert summary["models"] == ["known"]
    evaluation.cli([str(path)])
    assert json.loads(capsys.readouterr().out) == [summary]


@pytest.mark.parametrize("values", [
    [3.0], [1.5, 2, -0.5], [True, -1], [-2, 3], [1e16, 1.0, -1e16], [0.1] * 10,
])
def test_numeric_usage_matches_legacy_totals_and_completeness(tmp_path, capsys, values):
    rows = [dict(gameplay(i), schema_version=1, model_call=True,
                 usage={"input_tokens": value}) for i, value in enumerate(values)]
    path = tmp_path / "numeric-usage.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    expected_total = sum(values)
    expected_complete = all(type(value) is int for value in values)

    summary = evaluation.summarize(path)
    assert summary["input_tokens"] == expected_total
    assert type(summary["input_tokens"]) is type(expected_total)
    assert summary["token_usage_complete"] is expected_complete
    evaluation.cli([str(path)])
    result = json.loads(capsys.readouterr().out)[0]
    assert result["input_tokens"] == expected_total
    assert result["token_usage_complete"] is expected_complete


@pytest.mark.parametrize(("field", "invalid", "diagnostic"), [
    ("action", [], "Invalid attempt evidence"),
    pytest.param("latency_seconds", -1, "Invalid attempt outcome", id="negative-latency"),
    pytest.param("latency_seconds", 10**400, "Invalid attempt outcome", id="oversized-latency"),
])
def test_malformed_attempt_before_session_mismatch(
    monkeypatch, tmp_path, capsys, field, invalid, diagnostic,
):
    backend = ReceiptBackend()
    install_plan(monkeypatch, backend)
    first = controller(tmp_path, backend).step()
    first["attempt_outcomes"][0][field] = invalid
    path = tmp_path / "invalid-attempt.jsonl"
    path.write_text(json.dumps(first) + "\n" + json.dumps(gameplay(2, session="other")) + "\n")
    with pytest.raises(ValueError, match=diagnostic):
        evaluation.summarize(path)
    with pytest.raises(SystemExit) as exc:
        evaluation.cli([str(path)])
    assert exc.value.code == 2
    assert diagnostic in capsys.readouterr().err
