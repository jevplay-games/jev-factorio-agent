from copy import deepcopy
import json

import pytest

from jev_factorio.blocked_persistence import (
    _candidate_semantic_sha256,
    _selection_semantic_evidence,
    selection_batch_metadata,
)
from jev_factorio.judgments import question_batch
from test_recipe_transfer_chain import frontier


GATHER_ID = "factory:factory_extract:bootstrap:2545:iron-ore:7"
TRANSFER_ID = "factory:factory_insert:recipe:iron-plate"
TRANSFER_PROOF = "recipe_input_transfer_start_evidence"
MAX_BYTES = 48_000


@pytest.fixture
def prepared_frontier():
    snapshot, _, plans, rows, state, _ = frontier()
    context, questions, offered = question_batch(state, plans, max_bytes=MAX_BYTES)
    return snapshot.tick, plans, rows, context, questions, offered


def candidate_hashes(context, questions, offered, tick):
    metadata = selection_batch_metadata(
        context, questions, offered,
        state_sha256="a" * 64, frontier_sha256="b" * 64, current_tick=tick,
    )
    return {row["plan_id"]: row["candidate_sha256"] for row in metadata["offered"]}


def transfer_edges(evidence):
    return evidence[TRANSFER_ID][TRANSFER_PROOF]["recipe_dependency_chain"]["edges"]


def test_post_extraction_candidates_keep_full_semantic_identity(prepared_frontier):
    tick, plans, rows, context, questions, offered = prepared_frontier
    assert {plan.id for plan in plans} == {GATHER_ID, TRANSFER_ID}
    assert {plan.id for plan in offered} == {GATHER_ID, TRANSFER_ID}
    packet = json.dumps({"state": context, "questions": questions}, ensure_ascii=False)
    assert len(packet.encode("utf-8")) <= MAX_BYTES

    edges = transfer_edges(context["candidate_evidence"])
    assert [edge["recipe"] for edge in edges] == [
        {"shared_recipe_key": "transport-belt"},
        {"shared_recipe_key": "iron-plate"},
    ]
    expanded = _selection_semantic_evidence(context)
    assert [
        (edge["product"], edge["recipe"]["category"], edge["hand_category"])
        for edge in transfer_edges(expanded)
    ] == [("transport-belt", "crafting", True), ("iron-plate", "smelting", False)]

    factored_hashes = candidate_hashes(context, questions, offered, tick)
    for plan in plans:
        assert expanded[plan.id] == rows[plan.id], plan.id
        assert factored_hashes[plan.id] == _candidate_semantic_sha256(
            plan.to_dict(), rows[plan.id], current_tick=tick,
        ), plan.id


def test_transfer_recipe_change_updates_only_transfer_identity(prepared_frontier):
    tick, _, _, context, questions, offered = prepared_frontier
    baseline = candidate_hashes(context, questions, offered, tick)
    changed = deepcopy(context)
    changed["shared_recipes"]["transport-belt"]["ingredients"][0]["amount"] += 1
    mutated = candidate_hashes(changed, questions, offered, tick)

    assert mutated[TRANSFER_ID] != baseline[TRANSFER_ID]
    assert mutated[GATHER_ID] == baseline[GATHER_ID]


@pytest.mark.parametrize("mutation", ["missing_recipe", "malformed_reference"])
def test_transfer_recipe_reference_is_rejected(prepared_frontier, mutation):
    tick, _, _, context, questions, offered = prepared_frontier
    changed = deepcopy(context)
    if mutation == "missing_recipe":
        del changed["shared_recipes"]["transport-belt"]
    else:
        transfer_edges(changed["candidate_evidence"])[0]["recipe"]["extra"] = True

    with pytest.raises(ValueError, match="Invalid shared recipe reference"):
        candidate_hashes(changed, questions, offered, tick)
