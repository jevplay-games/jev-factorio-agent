from copy import deepcopy
import json

import pytest

from jev_factorio import iteration_timing as timing
from jev_factorio.latency_report import analyze


class BackendError(Exception):
    pass


def reject_response(_result):
    raise ValueError('rejected')


class Loop:
    profile_latency = True

    @timing.profiled_iteration
    def step(self, mode):
        if mode == 'empty':
            return
        if mode == 'error':
            def fail():
                raise BackendError('backend failure')
            timing.native_io('native_command', fail, request_bytes=3)
        else:
            def delegates():
                timing.native_io('native_command', lambda: 'ok', request_bytes=7)
                return timing.native_io('native_command', lambda: 'yes', request_bytes=None)
            assert timing.native_io('native_batch', delegates, request_bytes=100) == 'yes'
            try:
                timing.native_io('native_command', lambda: 'bad', request_bytes=4,
                                 check_response=reject_response)
            except ValueError:
                pass
            timing.native_io('native_command', lambda: 'ok', request_bytes=5)


def summary(mode):
    loop = Loop()
    if mode == 'error':
        with pytest.raises(BackendError):
            loop.step(mode)
    else:
        loop.step(mode)
    loop.step('empty')
    return timing.previous_timing(loop)


def report(path, value):
    path.write_text(json.dumps({'previous_iteration_timing': value}) + '\n')
    return analyze(path)


@pytest.mark.parametrize('mode', ['returned', 'error', 'empty'])
def test_genuine_summaries_validate_and_report(tmp_path, mode):
    value = summary(mode)
    assert value['partition_complete']
    assert timing.validate_timing(value) == value
    result = report(tmp_path / 'capture.jsonl', value)
    assert result['iteration_timing']['complete_iterations'] == 1
    if mode == 'returned':
        assert value['native_io'] == {
            'command_calls': 2, 'batch_calls': 1, 'failed_calls': 1,
            'request_bytes': 16, 'response_bytes': 8,
            'unknown_request_size_calls': 1, 'unknown_response_size_calls': 0,
        }
        assert value['phases']['native_batch']['failed'] == 0
        assert value['phases']['native_command']['failed'] == 1
    if mode == 'error':
        assert value['status'] == 'error'
        assert value['native_io']['unknown_response_size_calls'] == 1
        assert value['phases']['iteration']['failed'] == 1


@pytest.mark.parametrize('field,delta', [
    ('command_calls', 1), ('command_calls', -1),
    ('batch_calls', 1), ('batch_calls', -1),
    ('failed_calls', 1), ('failed_calls', -1),
])
def test_counter_mismatch_rejected_by_validator_and_report(tmp_path, field, delta):
    value = summary('returned')
    value['native_io'][field] += delta
    with pytest.raises(ValueError):
        timing.validate_timing(value)
    with pytest.raises(ValueError, match='Invalid latency record'):
        report(tmp_path / 'capture.jsonl', value)


@pytest.mark.parametrize('mode,status', [('returned', 'error'), ('error', 'returned')])
def test_status_root_mismatch_rejected(tmp_path, mode, status):
    value = summary(mode)
    value['status'] = status
    with pytest.raises(ValueError):
        timing.validate_timing(value)
    with pytest.raises(ValueError, match='Invalid latency record'):
        report(tmp_path / 'capture.jsonl', value)


@pytest.mark.parametrize('field', ['request_bytes', 'response_bytes'])
@pytest.mark.parametrize('incomplete', [False, True])
def test_bytes_without_operations_rejected(tmp_path, field, incomplete):
    value = summary('empty')
    if incomplete:
        value.update(partition_complete=False, totals_ns=None, phases={})
    value['native_io'][field] = 1
    with pytest.raises(ValueError):
        timing.validate_timing(value)
    with pytest.raises(ValueError, match='Invalid latency record'):
        report(tmp_path / 'capture.jsonl', value)


def test_incomplete_partition_keeps_real_io_without_phase_rows(tmp_path):
    value = deepcopy(summary('returned'))
    value.update(partition_complete=False, totals_ns=None, phases={})
    assert timing.validate_timing(value) == value
    result = report(tmp_path / 'capture.jsonl', value)
    assert result['iteration_timing']['incomplete_iterations'] == 1
    assert result['counts']['iteration_native_io:request_bytes'] == 16
