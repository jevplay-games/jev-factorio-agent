"""The traced synchronous request and canonical evidence share JSON identity."""
import json
from copy import deepcopy

import pytest

from jev_factorio.causal_trace import CausalTrace
from jev_factorio.request_order import RequestOrderError, reconstruct_request, snapshot_request
from jev_factorio.research_log import ResearchLogError


class Sink:
    def __init__(self):
        self.events = []

    def emit(self, kind, payload):
        self.events.append((kind, deepcopy(payload)))


class Client:
    def __init__(self):
        self.calls = []

    def evaluate(self, state, questions):
        self.calls.append((state, questions))
        return {}


@pytest.mark.parametrize("state,questions", [
    ({"nested": [{1: "one"}]}, {}),
    ({"nested": ({None: "none"},)}, {}),
    ({"nested": {True: "yes"}}, {}),
    ({"nested": {1.5: "number"}}, {}),
    ({"nested": {1: "number", "1": "text"}}, {}),
    ({}, {"question": {"extra": [{3: "three"}]}}),
    ({"nested": ["\ud800"]}, {}),
    ({"nested": {"\udfff": "value"}}, {}),
    ({}, {"question": {"extra": "\ud800"}}),
])
def test_invalid_requests_fail_before_sink_and_client(state, questions):
    with pytest.raises(RequestOrderError):
        snapshot_request(state, questions)
    sink, client = Sink(), Client()
    with pytest.raises(ResearchLogError):
        CausalTrace(sink, "test").client(client).evaluate(state, questions)
    assert client.calls == []
    assert sink.events == []


def test_cyclic_request_fails_before_sink_and_client():
    state = {"nested": []}
    state["nested"].append(state)
    with pytest.raises(RequestOrderError):
        snapshot_request(state, {})
    sink, client = Sink(), Client()
    with pytest.raises(ResearchLogError):
        CausalTrace(sink, "test").client(client).evaluate(state, {})
    assert not sink.events and not client.calls


def test_unicode_tuple_and_reconstruction_after_canonical_serialization():
    state = {"candidate_plans": {"終": {"text": "café 🌱"}, "a": {}},
             "nested": ({"日本語": ["☃", 7]},)}
    questions = {"終": {"type": "score", "criteria": ("低", "高")},
                 "a": {"criteria": {"終": "先", "a": "後"}}}
    original = deepcopy((state, questions))
    sink, client = Sink(), Client()
    CausalTrace(sink, "test").client(client).evaluate(state, questions)
    sent_state, sent_questions = client.calls[0]
    assert isinstance(sent_state["nested"], tuple)
    assert isinstance(sent_questions["終"]["criteria"], tuple)
    assert (state, questions) == original
    assert sent_state is not state and sent_questions is not questions

    payload = next(payload for kind, payload in sink.events if kind == "model_request")
    canonical = json.loads(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"))
    restored = reconstruct_request(canonical["state"], canonical["questions"],
                                   canonical["request_order"])
    normalized = json.loads(json.dumps({"state": sent_state, "questions": sent_questions},
                                       ensure_ascii=False))
    assert restored == normalized
    assert list(restored["questions"]) == ["終", "a"]
    assert list(restored["questions"]["a"]["criteria"]) == ["終", "a"]
    assert list(restored["state"]["candidate_plans"]) == ["終", "a"]
