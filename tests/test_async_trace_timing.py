"""Offline timing contract for standalone async model traces."""
import asyncio
from copy import deepcopy

import pytest

from jev_factorio.async_provider import RequestIdentity, make_result
from jev_factorio.causal_trace import CausalTrace
from jev_factorio.jev_client import AsyncTracedClient
import jev_factorio.jev_client as client_module


def sample(value):
    return {"wall_ns": value, "process_cpu_ns": value, "thread_cpu_ns": value,
            "_thread_id": 1}


class Sink:
    def __init__(self):
        self.events = []

    def emit(self, kind, payload):
        self.events.append((kind, deepcopy(payload)))


class Provider:
    model = "requested"

    def __init__(self, effect=None):
        self.effect = effect
        self.calls = 0

    async def evaluate(self, state, questions, *, identity, deadline=None):
        self.calls += 1
        if self.effect:
            await self.effect()
        return make_result(identity, {"n": self.calls}, {"tokens": self.calls},
                           self.model, "resolved", "a" * 64)


def setup(clock, profiling=True, effect=None):
    sink = Sink()
    trace = CausalTrace(sink, "test", timing_clock=clock)
    trace.profile_latency = profiling
    trace._session_id, trace.observation_id, trace.decision_id = "session", "obs", "decision"
    identity = RequestIdentity("session", "actor", "obs", "decision", "request")
    return trace, sink, identity, AsyncTracedClient(Provider(effect), trace)


def events(sink):
    return [payload for kind, payload in sink.events if kind.startswith("model_")]


def test_two_calls_measure_evaluate_and_response_to_next_request(monkeypatch):
    samples = iter(map(sample, [10, 30, 50, 80]))
    monkeypatch.setattr(client_module, "sample_clocks", lambda: next(samples), raising=False)
    gaps = iter(map(sample, [100, 160, 200]))
    trace, sink, identity, client = setup(lambda: next(gaps))
    trace._iteration_timing = {"nested": [1]}

    async def run():
        first = await client.evaluate({}, {}, identity=identity)
        trace._iteration_timing["nested"].append(2)
        second = await client.evaluate({}, {}, identity=identity)
        assert first.usage["tokens"] == 1 and second.usage["tokens"] == 2

    asyncio.run(run())
    assert [kind for kind, _ in sink.events] == ["model_request", "model_response"] * 2
    req1, res1, req2, res2 = events(sink)
    assert req1["previous_iteration_timing"] == {"nested": [1]}
    assert req2["previous_iteration_timing"] == {"nested": [1, 2]}
    assert res1["usage"] == {"tokens": 1} and res2["usage"] == {"tokens": 2}
    assert res1["client_evaluate_timing"]["wall_ns"] == 20
    assert res2["client_evaluate_timing"]["wall_ns"] == 30
    assert res2["inter_request_timing"]["wall_ns"] == 60
    assert "inter_request_timing" not in res1
    assert res2["client_evaluate_timing"]["scope"] == "clock_samples_around_client_evaluate_call"
    assert res2["inter_request_timing"]["scope"] == ('clock_sample_after_model_response_event_emission_to_clock_sample_after_next_model_request_emission_before_client_evaluate')
    assert trace._async_provider_call is None


@pytest.mark.parametrize("cancel", [False, True])
def test_error_and_cancellation_have_timing_and_release(monkeypatch, cancel):
    samples = iter(map(sample, [10, 25]))
    monkeypatch.setattr(client_module, "sample_clocks", lambda: next(samples), raising=False)
    async def fail():
        if cancel:
            raise asyncio.CancelledError()
        raise RuntimeError("provider failure")
    trace, sink, identity, client = setup(lambda: sample(40), effect=fail)
    with pytest.raises(asyncio.CancelledError if cancel else RuntimeError):
        asyncio.run(client.evaluate({}, {}, identity=identity))
    assert [kind for kind, _ in sink.events] == ["model_request", "model_response"]
    response = events(sink)[1]
    assert response["status"] == "error"
    assert response["client_evaluate_timing"]["wall_ns"] == 15
    assert trace._model_gap_start == sample(40)
    assert trace._async_provider_call is None


def test_changed_identity_never_emits_misattributed_response(monkeypatch):
    samples = iter(map(sample, [10, 25]))
    monkeypatch.setattr(client_module, "sample_clocks", lambda: next(samples), raising=False)
    trace, sink, identity, client = setup(lambda: sample(40))
    async def change():
        trace.decision_id = "changed"
    client._client.effect = change
    with pytest.raises(Exception, match="Causal context changed"):
        asyncio.run(client.evaluate({}, {}, identity=identity))
    assert [kind for kind, _ in sink.events] == ["model_request"]
    assert trace._failed and trace._async_provider_call is None
    assert trace._model_gap_start is None


def test_unavailable_clocks_are_unknown(monkeypatch):
    unknown = sample(None)
    monkeypatch.setattr(client_module, "sample_clocks", lambda: unknown, raising=False)
    trace, sink, identity, client = setup(lambda: unknown)
    async def run():
        await client.evaluate({}, {}, identity=identity)
        await client.evaluate({}, {}, identity=identity)
    asyncio.run(run())
    response = events(sink)[-1]
    for key in ("client_evaluate_timing", "inter_request_timing"):
        assert response[key]["wall_ns"] is None
        assert response[key]["complete"] is False


def test_profiling_disabled_never_reads_clocks(monkeypatch):
    def forbidden():
        raise AssertionError("unexpected clock read")
    monkeypatch.setattr(client_module, "sample_clocks", forbidden, raising=False)
    trace, sink, identity, client = setup(forbidden, profiling=False)
    asyncio.run(client.evaluate({}, {}, identity=identity))
    assert len(events(sink)) == 2
    assert all("client_evaluate_timing" not in event and "inter_request_timing" not in event
               and "previous_iteration_timing" not in event for event in events(sink))
    assert trace._async_provider_call is None


def test_failure_then_success_measures_gap(monkeypatch):
    samples = iter(map(sample, [10, 20, 30, 50]))
    gaps = iter(map(sample, [100, 140, 180]))
    monkeypatch.setattr(client_module, "sample_clocks", lambda: next(samples))
    async def fail():
        raise RuntimeError("failure")
    trace, sink, identity, client = setup(lambda: next(gaps), effect=fail)
    async def run():
        with pytest.raises(RuntimeError):
            await client.evaluate({}, {}, identity=identity)
        client._client.effect = None
        await client.evaluate({}, {}, identity=identity)
    asyncio.run(run())
    assert [kind for kind, _ in sink.events] == ["model_request", "model_response"] * 2
    assert events(sink)[3]["inter_request_timing"]["wall_ns"] == 40
    assert trace._async_provider_call is None


def test_competing_call_and_real_cancellation_release_reservation(monkeypatch):
    from jev_factorio.async_provider import AsyncProviderQueueFull
    monkeypatch.setattr(client_module, "sample_clocks", lambda: sample(10))
    entered = asyncio.Event()
    async def wait():
        entered.set()
        await asyncio.Event().wait()
    trace, sink, identity, client = setup(lambda: sample(20), effect=wait)
    async def run():
        task = asyncio.create_task(client.evaluate({}, {}, identity=identity))
        await entered.wait()
        with pytest.raises(AsyncProviderQueueFull):
            await client.evaluate({}, {}, identity=identity)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    assert [kind for kind, _ in sink.events] == ["model_request", "model_response"]
    assert events(sink)[1]["client_evaluate_timing"]["wall_ns"] == 0
    assert client._client.calls == 1 and trace._async_provider_call is None


def test_failed_response_emission_is_not_duplicated(monkeypatch):
    monkeypatch.setattr(client_module, "sample_clocks", lambda: sample(10))
    trace, sink, identity, client = setup(lambda: sample(20))
    emit = sink.emit
    def fail_response(kind, payload):
        emit(kind, payload)
        if kind == "model_response":
            raise OSError("storage failure")
    sink.emit = fail_response
    with pytest.raises(Exception, match="Causal event persistence failed"):
        asyncio.run(client.evaluate({}, {}, identity=identity))
    assert [kind for kind, _ in sink.events] == ["model_request", "model_response"]
    assert trace._failed and trace._async_provider_call is None
    assert trace._model_gap_start is None
