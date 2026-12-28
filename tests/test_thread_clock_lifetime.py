import copy
import gc
import json
import threading
import weakref

import pytest

from jev_factorio.causal_trace import CausalTrace
from jev_factorio.timing_attribution import elapsed_clocks, sample_clocks


def worker_samples(*readings):
    samples = []

    def run():
        for reading in readings:
            value = sample_clocks(wall_clock=lambda: reading,
                                  process_clock=lambda: reading * 2,
                                  thread_clock=lambda: reading * 3)
            # Model a recycled numeric ID independently of the host scheduler.
            value['_thread_id'] = 42
            samples.append(value)

    worker = threading.Thread(target=run)
    reference = weakref.ref(worker)
    worker.start()
    worker.join()
    del worker
    gc.collect()
    assert reference() is None
    return samples


def assert_interval(result, thread):
    assert result['complete'] is True
    assert result['wall_ns'] == 10
    assert result['process_cpu_ns'] == 20
    assert result['thread_cpu_ns'] == thread
    assert result['clocks']['thread_cpu'] == ('thread_time_ns' if thread is not None else None)


def test_distinct_worker_lifetimes_and_copied_same_worker_samples():
    first, second = worker_samples(10, 20)
    other, = worker_samples(20)
    assert_interval(elapsed_clocks(copy.deepcopy(first), copy.deepcopy(second), 'test'), 30)
    assert_interval(elapsed_clocks(copy.deepcopy(first), copy.deepcopy(other), 'test'), None)


@pytest.mark.parametrize('missing_first', [True, False])
def test_mixed_live_and_legacy_samples_are_not_compatible(missing_first):
    first, second = worker_samples(10, 20)
    legacy = first.copy() if missing_first else second.copy()
    legacy.pop('_thread_lifetime')
    start, end = (legacy, second) if missing_first else (first, legacy)
    assert_interval(elapsed_clocks(start, end, 'test'), None)


@pytest.mark.parametrize('invalid', [None, 0, 'same'])
def test_invalid_lifetime_evidence_is_not_accepted(invalid):
    first, second = worker_samples(10, 20)
    first['_thread_lifetime'] = second['_thread_lifetime'] = invalid
    assert_interval(elapsed_clocks(first, second, 'test'), None)


def test_trace_inter_request_interval_does_not_emit_private_evidence():
    first, = worker_samples(10)
    second, = worker_samples(20)
    clocks = iter([copy.deepcopy(first), copy.deepcopy(second), copy.deepcopy(second)])

    class Sink:
        def __init__(self):
            self.events = []

        def emit(self, kind, payload):
            self.events.append((kind, payload))

    class Client:
        model = 'offline'
        is_mock = True
        last_model = last_usage = None

        def evaluate(self, state, questions):
            return {'result': 'ok'}

    sink = Sink()
    trace = CausalTrace(sink, 'fixture', timing_clock=lambda: next(clocks))
    trace.profile_latency = True
    client = trace.client(Client())
    for _ in range(2):
        client.evaluate({'tick': 1}, {'next_action': {'type': 'choice', 'criteria': ['observe']}})
    responses = [payload for kind, payload in sink.events if kind == 'model_response']
    assert_interval(responses[1]['inter_request_timing'], None)
    emitted = json.dumps(sink.events)
    assert '_thread_lifetime' not in emitted
    assert '_thread_id' not in emitted
