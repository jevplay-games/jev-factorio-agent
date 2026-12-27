"""Offline pairing identity and report compatibility regression tests."""
import json

import pytest

from jev_factorio.research_evaluation import evaluate_run
from jev_factorio.research_events import EvidenceError
from jev_factorio.research_reports import METRICS, experiment_summary, write_report
from test_research_evaluation import make_run, rewrite


def run(root, name, condition, replicate, *, seed=None, pair_id=None, missing_tokens=False):
    path, manifest, events = make_run(root, name, condition, replicate)
    if seed is not None:
        manifest["world"]["seed"] = seed
    if pair_id is not None:
        manifest["pair_id"] = pair_id
    if missing_tokens:
        events[3]["payload"]["usage"] = None
    rewrite(path, manifest, events)
    return evaluate_run(path)


def test_colliding_sources_remain_unmatched_and_export_readable(tmp_path):
    items = [run(tmp_path, "collision-a", "A", 0, pair_id="[7,0]"),
             run(tmp_path, "collision-b", "B", 0)]
    report = experiment_summary(items, pair=("A", "B"))
    paired = report["paired"]
    assert paired["matched_pairs"] == 0 and paired["rows"] == []
    assert paired["unmatched"] == [
        {"experiment_id": "exp1", "pair_id": "[7,0]", "baseline_run_id": "collision-a",
         "treatment_run_id": None, "reasons": ["missing_counterpart"]},
        {"experiment_id": "exp1", "pair_id": "[7,0]", "baseline_run_id": None,
         "treatment_run_id": "collision-b", "reasons": ["missing_counterpart"]},
    ] or paired["unmatched"] == [
        {"experiment_id": "exp1", "pair_id": "[7,0]", "baseline_run_id": None,
         "treatment_run_id": "collision-b", "reasons": ["missing_counterpart"]},
        {"experiment_id": "exp1", "pair_id": "[7,0]", "baseline_run_id": "collision-a",
         "treatment_run_id": None, "reasons": ["missing_counterpart"]},
    ]
    assert report["runs_total"] == 2
    assert sum(group["runs_total"] for group in report["replicated"]) == 2
    assert all(paired["metrics"][m]["n_total"] == 0 for m in METRICS)
    output = tmp_path / "report"
    assert write_report(items, output, pair=("A", "B")) == report
    assert json.loads((output / "summary.json").read_text()) == report
    assert (output / "tables" / "pairs.jsonl").read_text() == ""
    assert experiment_summary(items[::-1], pair=("A", "B")) == report


def test_matching_identities_and_seed_types(tmp_path):
    items = []
    for condition in ("A", "B"):
        items.extend([run(tmp_path, condition + "explicit", condition, 0, pair_id="shared"),
                      run(tmp_path, condition + "implicit1", condition, 1),
                      run(tmp_path, condition + "implicit2", condition, 2,
                          missing_tokens=condition == "B"),
                      run(tmp_path, condition + "typed", condition, 3,
                          seed=10 if condition == "A" else "10")])
    paired = experiment_summary(items, pair=("A", "B"))["paired"]
    assert paired["matched_pairs"] == 3
    assert {row["pair_id"] for row in paired["rows"]} == {"shared", "[8,1]", "[9,2]"}
    assert len(paired["unmatched"]) == 2
    assert all(entry["reasons"] == ["missing_counterpart"] for entry in paired["unmatched"])
    assert paired["metrics"]["input_tokens"]["n_missing"] == 1
    assert next(row for row in paired["rows"] if row["pair_id"] == "[9,2]" and row["metric"] == "input_tokens")["delta"] is None


def test_true_duplicate_explicit_keys_still_rejected(tmp_path):
    items = [run(tmp_path, "one", "A", 0, pair_id="same"),
             run(tmp_path, "two", "A", 1, pair_id="same")]
    with pytest.raises(EvidenceError, match="Ambiguous duplicate pairing key"):
        experiment_summary(items)


def test_same_condition_distinct_sources_do_not_count_as_duplicate(tmp_path):
    items = [run(tmp_path, "one", "A", 0, pair_id="[8,1]"),
             run(tmp_path, "two", "A", 1)]
    assert experiment_summary(items)["runs_total"] == 2
