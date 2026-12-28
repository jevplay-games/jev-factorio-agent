"""Clock failures at audit boundaries must not permit repeated operations."""
import pytest

import jev_factorio.causal_trace as module
from jev_factorio.causal_trace import CausalTrace
from jev_factorio.research_log import ResearchLogError


class RecordingSink:
    def __init__(self):
        self.events = []

    def emit(self, kind, payload):
        self.events.append((kind, payload))


class ScriptedClock:
    def __init__(self, *values):
        self.values = iter(values)

    def __call__(self):
        value = next(self.values)
        if isinstance(value, BaseException):
            raise value
        return value


@pytest.mark.parametrize('clock_name', ['perf_counter_ns', 'process_time_ns'])
@pytest.mark.parametrize('error_type', [ValueError, KeyboardInterrupt, SystemExit, GeneratorExit])
def test_capture_start_clock_failure_freezes_trace(monkeypatch, clock_name, error_type):
    error = error_type('private clock failure')
    sink = RecordingSink()
    trace = CausalTrace(sink, 'test')
    effects = []
    # Wall is read at operation start/end and capture start; CPU at start and capture start.
    script = [1, 2, error] if clock_name == 'perf_counter_ns' else [1, error]
    monkeypatch.setattr(module.time, clock_name, ScriptedClock(*script))
    with pytest.raises(BaseException) as caught:
        trace.call('action_returned', lambda: effects.append('once'))
    if issubclass(error_type, Exception):
        assert isinstance(caught.value, ResearchLogError)
        assert 'private' not in str(caught.value)
    else:
        assert caught.value is error
    assert trace._failed
    with pytest.raises(ResearchLogError, match='Causal trace has failed'):
        trace.call('action_returned', lambda: effects.append('again'))
    assert effects == ['once']
    assert sink.events == []


@pytest.mark.parametrize('primary_type', [ValueError, KeyboardInterrupt, SystemExit, GeneratorExit])
@pytest.mark.parametrize('secondary_type', [ValueError, KeyboardInterrupt, SystemExit, GeneratorExit])
def test_gap_start_failure_during_operation_unwind_preserves_primary(primary_type, secondary_type):
    primary = primary_type('primary')
    secondary = secondary_type('secondary')
    sink = RecordingSink()
    trace = CausalTrace(sink, 'test', timing_clock=ScriptedClock(secondary))
    trace.profile_latency = True
    trace._model_gap_start = {'wall_ns': 123}
    effects = []

    def operation():
        effects.append('once')
        raise primary

    with pytest.raises(BaseException) as caught:
        trace.call('model_response', operation)
    assert caught.value is primary
    assert effects == ['once']
    assert sink.events[0][0] == 'model_response'
    assert sink.events[0][1]['status'] == 'error'
    assert trace._model_gap_start is None
    assert trace._finish_inter_request_timing() is None


def sample(value):
    return {'wall_ns': value, 'process_cpu_ns': value, 'thread_cpu_ns': value, '_thread_id': 1}


def test_normal_request_pair_records_inter_request_timing():
    class Client:
        def __init__(self):
            self.calls = 0

        def evaluate(self, state, questions):
            self.calls += 1
            return {}

    sink = RecordingSink()
    trace = CausalTrace(sink, 'test', timing_clock=ScriptedClock(sample(10), sample(25), sample(30)))
    trace.profile_latency = True
    client = Client()
    wrapped = trace.client(client)
    assert wrapped.evaluate({}, {}) == {}
    assert wrapped.evaluate({}, {}) == {}
    responses = [payload for kind, payload in sink.events if kind == 'model_response']
    assert len(responses) == 2 and client.calls == 2
    assert 'inter_request_timing' not in responses[0]
    assert responses[1]['inter_request_timing']['wall_ns'] == 15


def test_disabled_trace_does_not_read_clocks_or_capture(monkeypatch):
    trace = CausalTrace(None, 'test')
    def forbidden(*args, **kwargs):
        pytest.fail('disabled trace read a clock or captured a result')
    monkeypatch.setattr(module.time, 'perf_counter_ns', forbidden)
    monkeypatch.setattr(module.time, 'process_time_ns', forbidden)
    value = object()
    assert trace.call('action_returned', lambda: value, result=forbidden) is value
