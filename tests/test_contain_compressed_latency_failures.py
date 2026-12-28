"""Damaged gzip captures must not leak content or yield prefix reports."""
import gzip
import json

import pytest

from jev_factorio.latency_report import analyze, main


SECRET = 'fixture-secret-do-not-report'


def line(total):
    return (json.dumps({'session_id': SECRET, 'observation_profiles': [
        {'schema': 1, 'total_ns': total}]}) + '\n').encode()


def damaged_capture(kind):
    first = gzip.compress(line(10), mtime=0)
    if kind == 'missing_trailer':
        return first[:-8]
    if kind == 'corrupt_deflate':
        broken = bytearray(first)
        broken[10] = 0xff  # Invalid DEFLATE block type.
        return bytes(broken)
    if kind == 'bad_checksum':
        broken = bytearray(first)
        broken[-8] ^= 1
        return bytes(broken)
    second = bytearray(gzip.compress(line(20), mtime=0))
    second[-8] ^= 1
    return first + bytes(second)


@pytest.mark.parametrize('kind', ['missing_trailer', 'corrupt_deflate',
                                  'bad_checksum', 'second_member'])
def test_damaged_capture_fails_closed(tmp_path, capsys, kind):
    path = tmp_path / 'capture.jsonl.gz'
    path.write_bytes(damaged_capture(kind))
    with pytest.raises(ValueError) as error:
        analyze(path)
    assert SECRET not in str(error.value)
    with pytest.raises(SystemExit) as exit_info:
        main([str(path)])
    assert exit_info.value.code == 2
    output = capsys.readouterr()
    assert output.out == ''
    assert 'invalid latency capture' in output.err
    assert SECRET not in output.err
    assert 'Traceback' not in output.err


@pytest.mark.parametrize('members', [1, 2])
def test_intact_gzip_matches_plain_capture(tmp_path, members):
    lines = [line(10), line(20)]
    plain = tmp_path / 'capture.jsonl'
    compressed = tmp_path / 'capture.jsonl.gz'
    plain.write_bytes(b''.join(lines))
    compressed.write_bytes(
        gzip.compress(b''.join(lines), mtime=0) if members == 1 else
        b''.join(gzip.compress(row, mtime=0) for row in lines))
    expected = analyze(plain)
    actual = analyze(compressed)
    assert actual == expected
    assert actual['distributions']['observation_wall'] == {
        'count': 2, 'median_ns': 15, 'p95_ns': 20, 'total_ns': 30}
    assert SECRET not in json.dumps(actual)
