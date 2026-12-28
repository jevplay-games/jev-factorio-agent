"""Gameplay call summaries must describe possible measured durations."""
import gzip
import json

import pytest

from jev_factorio.latency_report import analyze
from jev_factorio.performance import PerformanceCounters


def current_record():
    counters = PerformanceCounters()
    counters.call('observation', 4, failed=True, cpu_ns=2)
    counters.call('observation', 6, cpu_ns=3)
    return {'performance': counters.snapshot()}


def write_rows(tmp_path, rows, compressed):
    path = tmp_path / ('gameplay.jsonl.gz' if compressed else 'gameplay.jsonl')
    opener = gzip.open if compressed else open
    with opener(path, 'wt', encoding='utf-8') as stream:
        for row in rows:
            stream.write(json.dumps(row) + '\n')
    return path


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('group,field,value', [
    (group, field, value)
    for group, fields in [('calls', ('count', 'failed', 'total_ns', 'max_ns')),
                          ('cpu_calls', ('count', 'total_ns', 'max_ns'))]
    for field in fields for value in (True, -1, None)
] + [
    ('calls', 'count', 0), ('cpu_calls', 'count', 0),
    ('calls', 'failed', 3),
    ('calls', 'max_ns', 11), ('cpu_calls', 'max_ns', 6),
    ('calls', 'total_ns', 13), ('cpu_calls', 'total_ns', 7),
])
def test_invalid_call_summary_rejected_at_its_line(tmp_path, compressed, group, field, value):
    bad = current_record()
    bad['performance'][group]['observation'][field] = value
    path = write_rows(tmp_path, [current_record(), bad], compressed)
    with pytest.raises(ValueError, match=r'Invalid latency record at line 2$'):
        analyze(path)


@pytest.mark.parametrize('compressed', [False, True])
@pytest.mark.parametrize('group', ['calls', 'cpu_calls'])
@pytest.mark.parametrize('damage', ['missing', 'bad_table', 'unknown_label'])
def test_incomplete_or_invalid_supplied_table_rejected(tmp_path, compressed, group, damage):
    bad = current_record()
    if damage == 'missing':
        del bad['performance'][group]['observation']['max_ns']
    elif damage == 'bad_table':
        bad['performance'][group] = []
    else:
        bad['performance'][group]['private'] = bad['performance'][group].pop('observation')
    with pytest.raises(ValueError, match=r'Invalid latency record at line 2$'):
        analyze(write_rows(tmp_path, [{}, bad], compressed))


@pytest.mark.parametrize('compressed', [False, True])
def test_mixed_legacy_current_and_zero_measurements(tmp_path, compressed):
    zero = PerformanceCounters()
    zero.call('observation', 0, cpu_ns=0)
    legacy = {'performance': {'schema': 1, 'checkpoint_ns': {'serialize_ns': 7}}}
    report = analyze(write_rows(tmp_path, [legacy, current_record(),
                                          {'performance': zero.snapshot()}], compressed))
    for group, total in [('calls', 10), ('cpu_calls', 5)]:
        assert report['counts'][f'per_record_{group}:observation:count'] == 3
        assert report['distributions'][f'per_record_{group}:observation'] == {
            'count': 2, 'median_ns': total / 2, 'p95_ns': total, 'total_ns': total}
    assert report['distributions']['per_record_checkpoint:serialize_ns']['total_ns'] == 7
