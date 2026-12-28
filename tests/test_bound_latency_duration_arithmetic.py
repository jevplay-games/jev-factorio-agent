"""Duration samples must be safe to summarize without exposing capture data."""
import gzip
import json
import traceback

import pytest

from jev_factorio import latency_report


SECRET = 'private-record-content'
HUGE = 10**400


def capture(tmp_path, compressed, profiles):
    path = tmp_path / ('gameplay.jsonl.gz' if compressed else 'gameplay.jsonl')
    data = ''.join(json.dumps({'session_id': SECRET, 'observation_profiles': profiles[i:i + 4]}) + '\n'
                   for i in range(0, len(profiles), 4)).encode()
    path.write_bytes(gzip.compress(data) if compressed else data)
    return path


def profile(duration):
    return {'schema': 1, 'total_ns': duration}


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('durations', [[HUGE, HUGE], [HUGE], [0, HUGE, 1]])
def test_unrepresentable_durations_fail_without_output(tmp_path, capsys, compressed, durations):
    path = capture(tmp_path, compressed, [profile(value) for value in durations])
    with pytest.raises(ValueError) as error:
        latency_report.analyze(path)
    assert SECRET not in ''.join(traceback.format_exception(error.value))
    with pytest.raises(SystemExit) as error:
        latency_report.main([str(path)])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert output.out == ''
    assert SECRET not in output.err and 'Traceback' not in output.err


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('durations,median,p95', [
    ([0], 0, 0), ([0, 10], 5, 10), ([0, 10, 20], 10, 20),
    (list(range(20)), 9.5, 18), ([0, 86_400_000_000_000], 43_200_000_000_000, 86_400_000_000_000),
])
def test_valid_durations_and_quantiles(tmp_path, capsys, compressed, durations, median, p95):
    path = capture(tmp_path, compressed, [profile(value) for value in durations])
    result = latency_report.analyze(path)
    assert result['distributions']['observation_wall'] == {
        'count': len(durations), 'median_ns': median, 'p95_ns': p95, 'total_ns': sum(durations)}
    assert 'observation_process_cpu' not in result['distributions']
    latency_report.main([str(path)])
    output = capsys.readouterr()
    assert json.loads(output.out) == result
    assert SECRET not in output.out and output.err == ''


def test_counts_are_not_duration_bounded(tmp_path):
    row = profile(0)
    row['calls'] = {'other': {'count': HUGE, 'total_ns': 0}}
    result = latency_report.analyze(capture(tmp_path, False, [row]))
    assert result['counts']['observation_calls:other:count'] == HUGE


def test_distribution_arithmetic_failure_is_sanitized(tmp_path, capsys, monkeypatch):
    path = capture(tmp_path, False, [profile(1), profile(2)])
    def fail(_values):
        raise ArithmeticError(SECRET)
    monkeypatch.setattr(latency_report.statistics, 'median', fail)
    with pytest.raises(ValueError) as error:
        latency_report.analyze(path)
    assert SECRET not in ''.join(traceback.format_exception(error.value))
    with pytest.raises(SystemExit) as error:
        latency_report.main([str(path)])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert output.out == '' and SECRET not in output.err and 'Traceback' not in output.err


@pytest.mark.parametrize('field', ['call', 'checkpoint'])
def test_other_duration_sources_are_bounded(tmp_path, field):
    row = {'session_id': SECRET, 'observation_profiles': [profile(0)]}
    if field == 'call':
        row['observation_profiles'][0]['calls'] = {'other': {'count': 1, 'total_ns': HUGE}}
    else:
        from jev_factorio.performance import CHECKPOINT_TIMINGS
        row['performance'] = {'schema': 1, 'checkpoint_ns': {next(iter(CHECKPOINT_TIMINGS)): HUGE}}
    path = tmp_path / 'gameplay.jsonl'
    path.write_text(json.dumps(row) + '\n')
    with pytest.raises(ValueError, match='Invalid latency duration arithmetic'):
        latency_report.analyze(path)


def test_per_record_arithmetic_failure_is_sanitized(tmp_path, capsys, monkeypatch):
    path = tmp_path / 'gameplay.jsonl'
    path.write_text(json.dumps({'session_id': SECRET, 'phases': [{}]}) + '\n')
    def fail(_phase):
        raise ArithmeticError(SECRET)
    monkeypatch.setattr(latency_report, 'validate_phase', fail)
    with pytest.raises(ValueError, match='Invalid latency record at line 1') as error:
        latency_report.analyze(path)
    assert SECRET not in ''.join(traceback.format_exception(error.value))
    with pytest.raises(SystemExit) as error:
        latency_report.main([str(path)])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert output.out == '' and SECRET not in output.err and 'Traceback' not in output.err
