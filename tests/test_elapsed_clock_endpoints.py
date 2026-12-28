import pytest

from jev_factorio.causal_trace import CausalTrace
from jev_factorio.timing_attribution import elapsed_clocks


MISSING = object()
CLOCKS = ('wall_ns', 'process_cpu_ns', 'thread_cpu_ns')


def sample(**changes):
    value = {'wall_ns': 10, 'process_cpu_ns': 10, 'thread_cpu_ns': 10,
             '_thread_id': 7}
    for key, item in changes.items():
        if item is MISSING:
            value.pop(key)
        else:
            value[key] = item
    return value


@pytest.mark.parametrize('key', CLOCKS)
@pytest.mark.parametrize(('before', 'after', 'expected'), [
    (MISSING, 20, None), (10, MISSING, None),
    (None, 20, None), (10, None, None),
    (True, 20, None), (10, False, None),
    (-1, 20, None), (10, -1, None),
    (11, 10, None), (0, 0, 0), (10, 10, 0), (0, 20, 20),
    (1.0, 20, None), (10, '20', None),
])
def test_each_clock_validates_both_endpoints_independently(key, before, after, expected):
    result = elapsed_clocks(sample(**{key: before}), sample(**{key: after}), 'fixture')
    assert result[key] == expected
    for other in set(CLOCKS) - {key}:
        assert result[other] == 0
    assert result['complete'] is (key == 'thread_cpu_ns' or expected is not None)
    assert result['clocks']['thread_cpu'] == (
        None if key == 'thread_cpu_ns' and expected is None else 'thread_time_ns')


@pytest.mark.parametrize(('before', 'after', 'expected'), [
    (MISSING, MISSING, None), (MISSING, 7, None), (7, MISSING, None),
    (None, None, None), (True, True, None), (7, True, None),
    ('7', '7', None), (7, 8, None), (0, 0, 0), (7, 7, 0),
])
def test_thread_clock_requires_explicit_matching_integer_id(before, after, expected):
    result = elapsed_clocks(sample(_thread_id=before), sample(_thread_id=after), 'fixture')
    assert result['thread_cpu_ns'] == expected
    assert result['clocks']['thread_cpu'] == ('thread_time_ns' if expected is not None else None)
    assert result['wall_ns'] == result['process_cpu_ns'] == 0
    assert result['complete'] is True


def test_injected_trace_clock_produces_content_free_partial_inter_request_timing():
    class Sink:
        def __init__(self):
            self.events = []

        def emit(self, event_type, payload):
            self.events.append((event_type, payload))

    class Client:
        model = 'offline'
        is_mock = True
        last_model = last_usage = None

        def evaluate(self, state, questions):
            return {'result': 'ok'}

    samples = iter((sample(wall_ns=-1, _thread_id=MISSING),
                    sample(wall_ns=30, process_cpu_ns=20, thread_cpu_ns=30,
                           _thread_id=MISSING),
                    sample()))
    sink = Sink()
    trace = CausalTrace(sink, 'fixture', timing_clock=lambda: next(samples))
    trace.profile_latency = True
    client = trace.client(Client())
    for _ in range(2):
        assert client.evaluate({'tick': 1}, {'next_action': {'type': 'choice',
                                                             'criteria': ['observe']}}) == {'result': 'ok'}
    responses = [payload for kind, payload in sink.events if kind == 'model_response']
    timing = responses[1]['inter_request_timing']
    assert timing == {
        'schema': 1, 'complete': False,
        'clocks': {'wall': 'perf_counter_ns', 'process_cpu': 'process_time_ns',
                   'thread_cpu': None},
        'wall_ns': None, 'process_cpu_ns': 10, 'thread_cpu_ns': None,
        'scope': 'clock_sample_after_model_response_event_emission_to_clock_sample_after_next_model_request_emission_before_client_evaluate',
        'cpu_scope': 'process_cpu_includes_other_python_threads; thread_cpu_is_current_thread',
    }
