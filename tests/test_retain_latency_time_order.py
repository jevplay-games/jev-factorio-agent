"""Gameplay UTC chronology and gap sampling across legacy untimed rows."""
import gzip
import json

import pytest

from jev_factorio.latency_report import analyze, main


GAP = 'record_utc_to_next_observe_utc_gap'
OBSERVATION = 'observe_utc_to_record_utc'
FIRST_RESULT = '2047-03-02T00:00:04+00:00'


@pytest.fixture(params=[False, True], ids=['plain', 'gzip'])
def write_capture(tmp_path, request):
    opener = gzip.open if request.param else open
    path = tmp_path / ('capture.jsonl.gz' if request.param else 'capture.jsonl')

    def write(rows):
        with opener(path, 'wt', encoding='utf-8') as stream:
            for row in rows:
                stream.write(json.dumps(row) + '\n')
        return path

    return write


def observation_start(at_utc):
    return [{'stage': 'observe', 'status': 'started', 'at_utc': at_utc,
             'seconds': None, 'error_code': None}]


@pytest.mark.parametrize('third', [
    pytest.param({'recorded_at_utc': '2047-03-02T01:00:03+01:00'}, id='result'),
    pytest.param({'recorded_at_utc': '2047-03-02T00:00:06+00:00',
                  'phases': observation_start('2047-03-02T00:00:03+00:00')},
                 id='observation'),
])
def test_rejects_utc_regression_across_untimed_row(write_capture, capsys, third):
    path = write_capture([{'recorded_at_utc': FIRST_RESULT}, {}, third])

    with pytest.raises(ValueError, match=r'^Invalid latency record at line 3$'):
        analyze(path)

    with pytest.raises(SystemExit) as exit_info:
        main([str(path)])
    assert exit_info.value.code == 2
    output = capsys.readouterr()
    assert output.out == ''
    assert output.err == 'Cannot report an incomplete, mixed or invalid latency capture.\n'


@pytest.mark.parametrize('value', ['', False, 0, 0.0, [], {}])
def test_rejects_explicit_false_valued_result_timestamp(write_capture, value):
    path = write_capture([{'recorded_at_utc': FIRST_RESULT},
                          {'recorded_at_utc': value}, {}])

    with pytest.raises(ValueError, match=r'^Invalid latency record at line 2$'):
        analyze(path)


@pytest.mark.parametrize('untimed', [{}, {'recorded_at_utc': None}],
                         ids=['omitted', 'null'])
def test_skips_gap_across_untimed_row_and_resumes_sampling(write_capture, capsys, untimed):
    rows = [
        {'recorded_at_utc': FIRST_RESULT,
         'phases': observation_start('2047-03-02T00:00:03+00:00')},
        untimed,
        {'recorded_at_utc': '2047-03-01T19:00:04-05:00',
         'phases': observation_start(FIRST_RESULT)},
    ]
    report = analyze(write_capture(rows))
    assert report['records'] == 3
    assert GAP not in report['distributions']
    assert report['distributions'][OBSERVATION]['count'] == 2

    rows.append({'recorded_at_utc': '2047-03-02T00:00:08+00:00',
                 'phases': observation_start('2047-03-02T00:00:07+00:00')})
    main([str(write_capture(rows))])
    output = capsys.readouterr()
    assert output.err == ''
    assert '2047-03-' not in output.out
    report = json.loads(output.out)
    assert report['records'] == 4
    assert report['distributions'][GAP] == {
        'count': 1, 'median_ns': 3_000_000_000, 'p95_ns': 3_000_000_000,
        'total_ns': 3_000_000_000,
    }
    assert report['distributions'][OBSERVATION]['count'] == 3
