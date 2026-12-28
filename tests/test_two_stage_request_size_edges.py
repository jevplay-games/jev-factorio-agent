"""Byte boundaries for the complete assessed choice, using an offline provider."""
from copy import deepcopy
import json

import pytest

from jev_factorio import two_stage_decision as protocol
from jev_factorio.backends.mock import MockBackend
from jev_factorio.jev_client import MockJevClient
from jev_factorio.judgments import question_batch, validate_answers
from jev_factorio.skills import Plan, Step


def wire_size(request):
    return len(json.dumps(request, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def prepared(order, limit=262144):
    snapshot = MockBackend().observe()
    plans = {
        "coal": Plan("coal", "stockpile_fuel", "Gather coal — carbón",
                     (Step("mine_coal", "inventory", "coal", 5),)),
        "walk": Plan("walk", "stockpile_fuel", "Reach coal — 石炭",
                     (Step("walk_to_coal", "near", "coal", 0.5),)),
    }
    offered = [plans[key] for key in order]
    state = {"facts": snapshot.for_jev(), "active_goal": "stockpile_fuel",
             "decision_protocol": protocol.PROTOCOL, "note": "électricité 石炭"}
    context, questions, batch = question_batch(state, offered, max_bytes=262144)
    assert [plan.id for plan in batch] == list(order)
    binding = {"session_id": snapshot.session_id, "target": "bootstrap_mining",
               "source_revision": {"commit": "a" * 40, "source_sha256": "b" * 64},
               "input_sha256": "1" * 64, "state_sha256": "2" * 64,
               "frontier_sha256": "3" * 64,
               "native_sha256": protocol.native_digest(snapshot),
               "confidence_floor": 0.45, "max_request_bytes": limit}
    return protocol.prepare(binding=binding, context=context, questions=questions,
                            offered=batch, input_candidate_ids=list(order))


class Provider(MockJevClient):
    def __init__(self, extra_text=""):
        self.calls = []
        self.extra_text = extra_text

    def evaluate(self, state, questions):
        self.calls.append((deepcopy(state), deepcopy(questions)))
        answers = super().evaluate(state, questions)
        if state["decision_phase"]["phase"] == "assessment" and self.extra_text:
            # Optional answer metadata is accepted by the normal validator and
            # retained in the choice's validated assessment, unlike score legends.
            answers[next(iter(answers))]["note"] = self.extra_text
        return answers


def assessed(record, extra_text=""):
    state, questions = protocol.assessment_request(record)
    answer = Provider(extra_text).evaluate(state, questions)
    validate_answers(questions, answer, record["prepared"]["answer_quantum"])
    record["assessment"] = answer
    return record


def assert_complete(request, order):
    assert set(request["state"]["candidate_plans"]) == set(order)
    assert set(request["questions"]["candidate"]["criteria"]) == set(order) | {"observe"}
    assessments = request["state"]["validated_assessments"]
    assert set(assessments) == set(order)
    assert all(assessments[key]["qualified"] and not assessments[key]["rejections"]
               for key in order)


@pytest.mark.parametrize("order", [("coal", "walk"), ("walk", "coal")])
def test_choice_builder_counts_utf8_and_never_prunes_at_boundary(order):
    record = assessed(prepared(order))
    request = protocol.choice_request(record)
    assert_complete(request, order)
    size = wire_size(request)
    assert size > len(json.dumps(request, ensure_ascii=False, allow_nan=False))
    state, questions = protocol.assessment_request(record)
    assert size < wire_size({"state": state, "questions": questions})
    # These choice-only boundaries cannot pass prepare's assessment size check.
    record["binding"]["max_request_bytes"] = size
    assert protocol.choice_request(record) == request
    record["binding"]["max_request_bytes"] = size - 1
    with pytest.raises(ValueError, match="exceeds the configured byte budget"):
        protocol.choice_request(record)


@pytest.mark.parametrize("order", [("coal", "walk"), ("walk", "coal")])
@pytest.mark.parametrize("offset", [0, -1])
def test_advance_bounds_choice_after_valid_assessment_and_persists_outcome(order, offset):
    # Valid, multibyte assessment metadata makes the reconstructed choice larger
    # than both prepared requests, so the integrated choice boundary is reachable.
    extra = "é石" * 2000
    probe = assessed(prepared(order), extra)
    request = protocol.choice_request(probe)
    size = wire_size(request)
    state, questions = protocol.assessment_request(probe)
    original = {"state": probe["prepared"]["context"],
                "questions": probe["prepared"]["questions"]}
    assert size - 1 >= max(wire_size({"state": state, "questions": questions}),
                           wire_size(original))
    record = prepared(order, size + offset)
    client, saved = Provider(extra), []
    result = protocol.advance(record, client, commit=lambda row: saved.append(deepcopy(row)),
                              fresh_native_digest=lambda: record["binding"]["native_sha256"])
    assert saved[0]["phase"] == "assessment_pending"
    assert saved[1]["phase"] == "assessment_received"
    assert saved[1]["assessment"] == probe["assessment"]
    assert saved[-1]["phase"] == "settled"
    if offset == 0:
        assert len(client.calls) == 2
        assert wire_size({"state": client.calls[1][0], "questions": client.calls[1][1]}) == size
        assert_complete(saved[-1]["choice_request"], order)
        assert saved[-1]["outcome"] == "selected"
        assert result.plan_id in order
    else:
        assert len(client.calls) == 1
        assert saved[-1]["outcome"] == "request_rejected"
        assert saved[-1]["choice_request"] is None and saved[-1]["choice"] is None
        assert result.plan_id is None
        restarted, restart_saves = Provider(extra), []
        resumed = protocol.advance(saved[-1], restarted, commit=restart_saves.append,
                                   fresh_native_digest=lambda: record["binding"]["native_sha256"])
        assert restarted.calls == [] and restart_saves == []
        assert resumed.plan_id is None and resumed.diagnostics["outcome"] == "request_rejected"


def test_prepare_refuses_budget_below_assessment_before_provider_dispatch():
    order = ("coal", "walk")
    record = prepared(order)
    state, questions = protocol.assessment_request(record)
    limit = wire_size({"state": state, "questions": questions}) - 1
    client = Provider()
    with pytest.raises(ValueError):
        prepared(order, limit)
    assert client.calls == []
