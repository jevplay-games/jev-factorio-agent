"""Optional gap-clock failures must not change provider or audit behavior."""
import pytest

from jev_factorio.causal_trace import CausalTrace
from jev_factorio.research_log import ResearchLogError


def sample(value):
    return {'wall_ns': value, 'process_cpu_ns': value, 'thread_cpu_ns': value,
            '_thread_id': 1}


class Sink:
    def __init__(self, fail_at=None):
        self.events = []
        self.fail_at = fail_at

    def emit(self, kind, payload):
        if kind == self.fail_at:
            raise OSError('audit failure')
        self.events.append((kind, payload))


class Client:
    def __init__(self, error=None):
        self.calls = 0
        self.error = error

    def evaluate(self, state, questions):
        self.calls += 1
        if self.error:
            raise self.error
        return {'answer': self.calls}


class Clock:
    def __init__(self, sink, script):
        self.sink = sink
        self.script = iter(script)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        boundary, value = next(self.script)
        assert self.sink.events[-1][0] == boundary
        if isinstance(value, BaseException):
            raise value
        return sample(value)


@pytest.mark.parametrize('script,missing', [
    ([('model_response', ValueError('clock')), ('model_response', 20),
      ('model_request', 25), ('model_response', 30)], 1),
    ([('model_response', 10), ('model_request', ValueError('clock')),
      ('model_response', 20), ('model_request', 25), ('model_response', 30)], 1),
])
def test_gap_clock_recovers_at_each_boundary(script, missing):
    sink = Sink()
    clock = Clock(sink, script)
    trace = CausalTrace(sink, 'test', timing_clock=clock)
    trace.profile_latency = True
    provider = Client()
    client = trace.client(provider)
    assert [client.evaluate({}, {}) for _ in range(3)] == [
        {'answer': 1}, {'answer': 2}, {'answer': 3}]
    assert provider.calls == 3
    assert clock.calls == len(script)
    assert [kind for kind, _ in sink.events] == ['model_request', 'model_response'] * 3
    responses = [payload for kind, payload in sink.events if kind == 'model_response']
    assert 'inter_request_timing' not in responses[0]
    assert 'inter_request_timing' not in responses[missing]
    assert responses[2]['inter_request_timing']['wall_ns'] == 5


def test_disabled_profiling_does_not_sample(monkeypatch):
    import jev_factorio.causal_trace as module

    def forbidden():
        pytest.fail('profiling clock sampled')

    monkeypatch.setattr(module, 'sample_clocks', forbidden)
    sink = Sink()
    provider = Client()
    trace = CausalTrace(sink, 'test', timing_clock=forbidden)
    client = trace.client(provider)
    assert [client.evaluate({}, {}) for _ in range(2)] == [{'answer': 1}, {'answer': 2}]
    assert provider.calls == 2
    assert [kind for kind, _ in sink.events] == ['model_request', 'model_response'] * 2
    assert all('inter_request_timing' not in payload for _, payload in sink.events)


@pytest.mark.parametrize('boundary', ['start', 'end'])
@pytest.mark.parametrize('error_type', [KeyboardInterrupt, SystemExit, GeneratorExit])
def test_gap_clock_preserves_interrupts(boundary, error_type):
    error = error_type('interrupt')
    sink = Sink()
    script = [('model_response', error)] if boundary == 'start' else [
        ('model_response', 10), ('model_request', error)]
    trace = CausalTrace(sink, 'test', timing_clock=Clock(sink, script))
    trace.profile_latency = True
    provider = Client()
    client = trace.client(provider)
    with pytest.raises(error_type) as caught:
        client.evaluate({}, {})
        if boundary == 'end':
            client.evaluate({}, {})
    assert caught.value is error
    assert provider.calls == 1
    assert [kind for kind, _ in sink.events] == (
        ['model_request', 'model_response'] + (['model_request'] if boundary == 'end' else []))


def test_provider_failure_remains_primary_when_gap_clock_fails():
    error = ValueError('provider failure')
    sink = Sink()
    trace = CausalTrace(sink, 'test', timing_clock=Clock(sink, [
        ('model_response', OSError('clock'))]))
    trace.profile_latency = True
    provider = Client(error)
    with pytest.raises(ValueError) as caught:
        trace.client(provider).evaluate({}, {})
    assert caught.value is error
    assert provider.calls == 1
    assert [kind for kind, _ in sink.events] == ['model_request', 'model_response']
    assert sink.events[-1][1]['status'] == 'error'


@pytest.mark.parametrize('failure', ['model_request', 'model_response'])
def test_audit_failure_stops_further_calls(failure):
    sink = Sink(fail_at=failure)
    trace = CausalTrace(sink, 'test')
    trace.profile_latency = True
    provider = Client()
    client = trace.client(provider)
    with pytest.raises(ResearchLogError):
        client.evaluate({}, {})
    with pytest.raises(ResearchLogError):
        client.evaluate({}, {})
    assert provider.calls == (0 if failure == 'model_request' else 1)
