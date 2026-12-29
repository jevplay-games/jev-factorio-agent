"""Summarize evidence logs without relabeling mock runs as live benchmarks."""
from __future__ import annotations

import argparse
import json
import math
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from .research_events import MAX_LINE_BYTES, EvidenceError, load_json
from .research_evaluation import evaluate_run
from .research_reports import experiment_summary, write_report
from .telemetry import WAIT_ACTIONS, validate_attempt
from .wait_record_codec import MAX_RECORD_BYTES


_FORMAT_PROBE_MAX_LINE_BYTES = max(MAX_LINE_BYTES, MAX_RECORD_BYTES)


def _legacy_identity(record: dict) -> tuple:
    identity = tuple(record.get(key) for key in (
        "session_id", "world_kind", "target", "policy", "requested_model"))
    try:
        hash(identity)
    except TypeError as exc:
        raise ValueError("Invalid evaluation identity") from exc
    return identity


def read_records(path: Path) -> list[dict]:
    from .wait_record_codec import iter_stream
    with path.open("rb") as stream:
        records = list(iter_stream(stream, "gameplay", max_records=None, skip_blank=True))
    if not records:
        raise ValueError("Empty evaluation log")
    if any(not isinstance(r, dict) or r.get("controller") != "hierarchical" for r in records):
        raise ValueError("Do not mix sessions, policies, targets, or log schemas")
    identity = {_legacy_identity(r) for r in records}
    if len(identity) != 1:
        raise ValueError("Do not mix sessions, policies, targets, or log schemas")
    return records


class _AttemptCounts:
    def __init__(self) -> None:
        self.identities = {}
        self.finished = {}
        self.legacy = False
        self.legacy_verified_action_records = 0

    def add(self, record: dict) -> None:
        version = record.get("schema_version", 1)
        if type(version) is not int or version not in {1, 2}:
            raise ValueError("Unsupported evaluation schema")
        if version == 1:
            self.legacy = True
            if record.get("background_attempt") is not None:
                raise ValueError("Legacy evaluation schema has unsupported background attempt")
            if record.get("verified") is True:
                try:
                    if record.get("action") not in {"observe", "verify", *WAIT_ACTIONS}:
                        self.legacy_verified_action_records += 1
                except TypeError as exc:
                    raise ValueError("Invalid verified legacy action") from exc
            return
        if "attempt" not in record or not isinstance(record.get("attempt_outcomes"), list):
            raise ValueError("Missing version 2 attempt evidence")
        if len(record["attempt_outcomes"]) > 64:
            raise ValueError("Unbounded attempt outcome history")
        evidence = [(a, True) for a in record["attempt_outcomes"]]
        if record["attempt"] is not None:
            evidence.append((record["attempt"], False))
        background_attempt = record.get("background_attempt")
        if background_attempt is not None:
            background_schema = record.get("background_schema")
            if type(background_schema) is not int or background_schema not in {2, 3}:
                raise ValueError("Unsupported background attempt schema")
            evidence.append((background_attempt, False))
        for attempt, complete in evidence:
            try:
                validate_attempt(attempt, finished=complete)
            except (TypeError, OverflowError) as exc:
                raise ValueError("Invalid attempt evidence") from exc
            key = attempt["id"]
            identity = {k: attempt[k] for k in (
                "origin", "action", "plan_id", "step_index", "step_sha256", "started_tick",
                "started_at_utc", "process_id", "expected_unit_number", "receipt",
            )}
            if key in self.identities and self.identities[key] != identity:
                raise ValueError("Conflicting attempt identity")
            self.identities[key] = identity
            if complete:
                if key in self.finished and self.finished[key] != attempt:
                    raise ValueError("Conflicting attempt outcome")
                self.finished[key] = attempt

    def result(self) -> dict:
        verified = [a for a in self.finished.values() if a["outcome"] == "verified"]
        actions = sum(a["action"] not in WAIT_ACTIONS for a in verified)
        return {
            "verified_actions": None if self.legacy else actions,
            "identified_verified_actions": actions,
            "verified_waits": sum(a["action"] in WAIT_ACTIONS for a in verified),
            "identified_attempts": len(self.identities),
            "legacy_records_present": self.legacy,
            "attempt_count_scope": "Unique IDs present in log, including carried checkpoint outcomes; not a full-campaign total",
            "legacy_verified_action_records": self.legacy_verified_action_records,
            "verification_latency_seconds": [a["latency_seconds"] for a in verified
                                              if a["latency_seconds"] is not None],
            "unknown_verification_latencies": sum(a["latency_seconds"] is None for a in verified),
        }


class _ProductionDelta:
    """Validate each snapshot, retaining only endpoint and previous counters."""

    def __init__(self) -> None:
        self.first = None
        self.previous = None
        self.unknown = False

    @staticmethod
    def _counters(record: dict, field: str) -> dict | None:
        state = record.get(field)
        factory = state.get("factory") if isinstance(state, dict) else None
        if not isinstance(factory, dict) or "produced" not in factory or factory["produced"] is None:
            return None
        produced = factory["produced"]
        if not isinstance(produced, dict):
            raise ValueError("Invalid production counter map")
        for value in produced.values():
            if type(value) not in {int, float}:
                raise ValueError("Invalid production counter")
            try:
                valid = math.isfinite(value) and value >= 0
            except OverflowError:
                valid = False
            if not valid:
                raise ValueError("Invalid production counter")
        return produced

    def add(self, record: dict) -> None:
        for field in ("state", "after_state"):
            current = self._counters(record, field)
            if current is None:
                self.unknown = True
            elif self.first is None:
                self.first = current
            if current is not None and self.previous is not None:
                keys = self.previous.keys() | current.keys()
                if any(current.get(key, 0) < self.previous.get(key, 0) for key in keys):
                    self.unknown = True
            self.previous = current

    def result(self) -> dict | None:
        if self.unknown or self.first is None or self.previous is None:
            return None
        return {key: self.previous.get(key, 0) - self.first.get(key, 0)
                for key in self.first.keys() | self.previous.keys()}


def _summarize_legacy(path: Path) -> dict:
    from .wait_record_codec import iter_stream

    attempts = _AttemptCounts()
    production = _ProductionDelta()
    last = None
    count = calls = 0
    token_usage_complete = True
    models = set()
    observed_victory = False

    def token_counts(stream: BinaryIO) -> Iterator[int | float]:
        nonlocal count, calls, last, observed_victory, token_usage_complete
        identity = None
        for record in iter_stream(stream, "gameplay", max_records=None, skip_blank=True):
            if not isinstance(record, dict) or record.get("controller") != "hierarchical":
                raise ValueError("Do not mix sessions, policies, targets, or log schemas")
            current_identity = _legacy_identity(record)
            if count and current_identity != identity:
                raise ValueError("Do not mix sessions, policies, targets, or log schemas")
            identity = current_identity
            count += 1
            attempts.add(record)
            production.add(record)
            if not observed_victory:
                after = record.get("after_state")
                if not isinstance(after, dict):
                    raise ValueError("Invalid evaluation after_state")
                observed_victory = (after.get("victory") is True
                                    and after.get("victory_source") == "native:base-game-rocket-launch")
            if record.get("model_call"):
                calls += 1
                usage = record.get("usage") or {}
                if not isinstance(usage, dict):
                    raise ValueError("Invalid model usage")
                tokens = usage.get("input_tokens", 0)
                if not isinstance(tokens, (int, float)):
                    raise ValueError("Invalid model usage input_tokens")
                token_usage_complete &= type(usage.get("input_tokens")) is int
                model = record.get("resolved_model")
                if model:
                    try:
                        models.add(model)
                    except TypeError as exc:
                        raise ValueError("Invalid resolved_model") from exc
                yield tokens
            last = {key: record[key] for key in ("session_id", "world_kind", "target", "policy", "status")
                    if key in record}
            last["reason"] = record.get("reason")
            last["completed_goals"] = record.get("completed_goals", {})

    with path.open("rb") as stream:
        try:
            input_tokens = sum(token_counts(stream))
        except OverflowError as exc:
            raise ValueError("Invalid model usage input_tokens") from exc
    if last is None:
        raise ValueError("Empty evaluation log")
    try:
        sorted_models = sorted(models)
    except TypeError as exc:
        raise ValueError("Incomparable resolved_model values") from exc
    return {
        "session_id": last["session_id"], "world_kind": last["world_kind"],
        "target": last["target"], "policy": last["policy"],
        "evidence_class": "synthetic" if last["world_kind"] == "mock" else "tool-assisted",
        "terminal_status": last["status"], "terminal_reason": last["reason"],
        "records": count, "model_calls": calls,
        **attempts.result(),
        "observed_production_delta": production.result(),
        "milestones": last["completed_goals"],
        "native_victory_event_observed": observed_victory and last["world_kind"] != "mock",
        "input_tokens": input_tokens,
        "token_usage_complete": token_usage_complete,
        "models": sorted_models,
    }


def _is_research(path: Path) -> bool:
    if path.is_dir():
        return True
    with path.open("rb") as stream:
        while line := stream.readline(_FORMAT_PROBE_MAX_LINE_BYTES + 1):
            if len(line) > _FORMAT_PROBE_MAX_LINE_BYTES:
                raise EvidenceError("Oversized evaluation log record")
            if line.strip():
                first = load_json(line)
                return any(key in first for key in ("schema", "event_type", "event_hash"))
    raise EvidenceError("Empty evaluation log")


def summarize(path: Path, *, manifest_path: Path | None = None,
              allow_mixed_treatments: bool = False) -> dict:
    """Keep the legacy API; event runs additionally require a bound manifest."""
    path = Path(path)
    if _is_research(path):
        return evaluate_run(path, manifest_path=manifest_path,
                            allow_mixed_treatments=allow_mixed_treatments).summary
    if manifest_path or allow_mixed_treatments:
        raise EvidenceError("Research options cannot authenticate a legacy log")
    return _summarize_legacy(path)


def cli(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("logs", nargs="+", type=Path, help="Legacy JSONL, event JSONL, or run directories")
    parser.add_argument("--manifest", type=Path, help="Manifest for a single event input")
    parser.add_argument("--output-dir", type=Path, help="New report directory; existing paths are never overwritten")
    parser.add_argument("--parquet", action="store_true", help="Also export typed Parquet (requires evaluation extra)")
    parser.add_argument("--pair", nargs=2, metavar=("BASELINE", "TREATMENT"), help="Compare matched condition labels")
    parser.add_argument("--allow-mixed-treatments", action="store_true",
                        help="Inspect mixed treatments; never pool them or bypass integrity validation")
    args = parser.parse_args(argv)
    try:
        kinds = [_is_research(path) for path in args.logs]
        if any(kinds) and not all(kinds):
            raise EvidenceError("Do not mix legacy and research event inputs")
        if args.manifest and len(args.logs) != 1:
            raise EvidenceError("--manifest requires exactly one event input")
        if args.parquet and not args.output_dir:
            raise EvidenceError("--parquet requires --output-dir")
        if not any(kinds):
            if args.manifest or args.output_dir or args.parquet or args.pair or args.allow_mixed_treatments:
                raise EvidenceError("Research reports require event inputs; legacy logs remain unauthenticated")
            result = [_summarize_legacy(path) for path in args.logs]
        else:
            evaluations = [evaluate_run(path, manifest_path=args.manifest,
                                       allow_mixed_treatments=args.allow_mixed_treatments) for path in args.logs]
            options = {"pair": tuple(args.pair) if args.pair else None,
                       "allow_mixed_treatments": args.allow_mixed_treatments}
            result = (write_report(evaluations, args.output_dir, parquet=args.parquet, **options)
                      if args.output_dir else experiment_summary(evaluations, **options))
        print(json.dumps(result, indent=2, allow_nan=False))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    cli()
