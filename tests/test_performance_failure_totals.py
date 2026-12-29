"""Failure totals remain cumulative while call rows are merged."""
import gzip
import json

import pytest

from jev_factorio.performance import PerformanceCounters, summarize


def _record(*calls):
    counters = PerformanceCounters()
    for name, failed, duration in calls:
        counters.call(name, duration, failed=failed)
    return {'action': 'observe', 'phases': [], 'performance': counters.snapshot()}


def _write_rows(tmp_path, rows, compressed):
    path = tmp_path / ('gameplay.jsonl.gz' if compressed else 'gameplay.jsonl')
    opener = gzip.open if compressed else open
    with opener(path, 'wt', encoding='utf-8') as stream:
        for row in rows:
            stream.write(json.dumps(row) + '\n')
    return path


@pytest.mark.parametrize('compressed', [False, True])
def test_summarize_preserves_failed_totals_across_interleaved_records(
        tmp_path, compressed, monkeypatch, capsys):
    rows = [
        _record(('observation', True, 4), ('model_response', False, 10)),
        {'action': 'observe'},  # Legacy records are counted without call data.
        _record(('observation', False, 8)),  # model_response is absent here.
        _record(('model_response', True, 12)),
        _record(('observation', True, 6), ('model_response', False, 14)),
        _record(('observation', False, 16), ('model_response', False, 18)),
    ]
    path = _write_rows(tmp_path, rows, compressed)
    report = summarize(path)

    assert report['records'] == 6
    assert report['instrumented_records'] == 5
    assert report['legacy_records'] == 1
    assert report['calls']['observation'] == {
        'count': 4, 'failed': 2, 'total_ns': 34, 'max_ns': 16, 'mean_ns': 8.5,
    }
    assert report['calls']['model_response'] == {
        'count': 4, 'failed': 1, 'total_ns': 54, 'max_ns': 18, 'mean_ns': 13.5,
    }

    # Public CLI JSON carries the same cumulative counts.
    from jev_factorio.performance import cli
    monkeypatch.setattr('sys.argv', ['jev-factorio-performance', str(path)])
    cli()
    decoded = json.loads(capsys.readouterr().out)
    assert decoded['calls']['observation']['failed'] == 2
    assert decoded['calls']['model_response']['failed'] == 1
