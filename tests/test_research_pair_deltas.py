"""Offline regressions for precision in paired run comparisons."""
import json
import math

import pytest

from jev_factorio.research_evaluation import evaluate_run
from jev_factorio.research_reports import experiment_summary, write_report
from test_research_evaluation import make_run, rewrite


def test_paired_integer_deltas_and_json_export(tmp_path):
    boundary = 2**53
    maximum = 2**63 - 1
    cases = [(boundary, boundary + 1), (boundary + 1, boundary),
             (10, 13), (20, None), (maximum - 1, maximum)]
    evaluations = []
    for replicate, counts in enumerate(cases):
        for condition, count in zip(("A", "B"), counts):
            path, manifest, events = make_run(
                tmp_path, f"{condition}{replicate}", condition, replicate,
                tokens=count if count is not None else 20,
            )
            events[3]["payload"]["usage"]["input_tokens"] = count
            events[3]["payload"]["usage"]["output_tokens"] = count
            rewrite(path, manifest, events)
            evaluation = evaluate_run(path)
            # Exercise the other metric types without changing pairing provenance.
            evaluation.summary["target_achieved"] = condition == "B"
            evaluation.summary["wall_elapsed_seconds"] = 1.25 if condition == "A" else 1.75
            evaluations.append(evaluation)

    report = experiment_summary(evaluations, pair=("A", "B"))
    paired = report["paired"]
    assert paired["matched_pairs"] == len(cases)
    assert paired["unmatched"] == []
    for metric in ("input_tokens", "output_tokens"):
        rows = sorted((row for row in paired["rows"] if row["metric"] == metric),
                      key=lambda row: row["baseline_run_id"])
        assert [row["delta"] for row in rows] == [1.0, -1.0, 3.0, None, 1.0]
        for row, (baseline, treatment) in zip(rows, cases):
            assert row["baseline"] == float(baseline)
            assert row["treatment"] == (float(treatment) if treatment is not None else None)
        stats = paired["metrics"][metric]
        assert stats == {"n_total": 5, "n_observed": 4, "n_missing": 1,
                         "mean": 1.0, "sample_sd": pytest.approx(math.sqrt(8 / 3)),
                         "min": -1.0, "max": 3.0}
    assert all(row["delta"] == 1.0 for row in paired["rows"]
               if row["metric"] == "target_achieved")
    assert all(row["delta"] == 0.5 for row in paired["rows"]
               if row["metric"] == "wall_elapsed_seconds")

    output = tmp_path / "report"
    assert write_report(evaluations, output, pair=("A", "B")) == report
    assert json.loads((output / "summary.json").read_text()) == report
    rows = [json.loads(line) for line in (output / "tables" / "pairs.jsonl").read_text().splitlines()]
    assert rows == paired["rows"]
