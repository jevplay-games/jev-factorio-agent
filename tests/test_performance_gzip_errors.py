"""The offline performance report rejects a damaged gzip stream as a whole."""
import gzip
import json
import subprocess
import sys
import zlib

import pytest

from jev_factorio import performance
from jev_factorio.wait_record_codec import Encoder, encode_line, iter_stream


PAYLOAD_MARKER = 'fixture-private-gameplay-content'
LEGACY_LINE = (json.dumps({'action': 'observe', 'note': PAYLOAD_MARKER}) + '\n').encode()


@pytest.fixture
def wait_lines():
    encoder = Encoder('gameplay')
    lines = []
    for tick in (10, 11):
        counters = performance.PerformanceCounters()
        counters.call('observation', tick, failed=tick == 11)
        row = {
            'action': 'observe', 'phases': [], 'performance': counters.snapshot(),
            'tick': tick, 'state': {'tick': tick}, 'after_state': {'tick': tick},
            'session_id': 'session-fixture', 'process_id': 'process-fixture',
            'code_revision': {'commit': 'a' * 40, 'source_sha256': 'b' * 64},
            'world_kind': 'fle', 'target': 'rocket_launch', 'policy': 'jev',
            'stable_context': [PAYLOAD_MARKER] * 256,
        }
        prepared = encoder.prepare(row, wait=tick == 11)
        assert prepared.is_delta == (tick == 11)
        line = encode_line(prepared)
        encoder.commit(prepared, len(line))
        lines.append(line)
    return tuple(lines)


@pytest.fixture(params=['truncated-footer', 'damaged-deflate', 'corrupt-second-member'])
def damaged_log(request, tmp_path, wait_lines):
    path = tmp_path / 'private-gameplay.jsonl.gz'
    first_member = gzip.compress(b''.join(wait_lines), mtime=0)
    if request.param == 'truncated-footer':
        contents = first_member[:-4]
        error = EOFError
    elif request.param == 'damaged-deflate':
        # gzip.compress emits a ten-byte header. Set the first DEFLATE block's
        # two BTYPE bits to 11, a reserved value the decoder must reject.
        contents = first_member[:10] + bytes([first_member[10] | 0b110]) + first_member[11:]
        error = zlib.error
    else:
        second_member = bytearray(gzip.compress(LEGACY_LINE, mtime=0))
        second_member[-8] ^= 1  # The first byte of the CRC32 in the gzip footer.
        contents = first_member + second_member
        error = gzip.BadGzipFile
    path.write_bytes(contents)

    # Check the fixtures directly, including that the codec reconstructs the
    # compact wait before the two late failures are encountered.
    with gzip.open(path, 'rb') as stream:
        records = iter_stream(stream, 'gameplay')
        if request.param != 'damaged-deflate':
            assert [next(records)['tick'], next(records)['tick']] == [10, 11]
        with pytest.raises(error):
            list(records)
    return path


def _run_command(path):
    return subprocess.run(
        [sys.executable, '-m', 'jev_factorio.performance', str(path)],
        capture_output=True, text=True, check=False,
    )


def test_damaged_gzip_reader_raises_instead_of_returning_partial_summary(damaged_log):
    with pytest.raises((OSError, ValueError)):
        performance.summarize(damaged_log)


def test_damaged_gzip_command_exits_with_only_the_redacted_error(damaged_log):
    result = _run_command(damaged_log)

    assert result.returncode == 2
    assert result.stdout == ''
    assert result.stderr == 'Could not read a complete, valid performance stream.\n'


@pytest.mark.parametrize('compressed', [False, True], ids=['plain-jsonl', 'multi-member-gzip'])
def test_complete_log_keeps_waits_timings_and_legacy_counts(tmp_path, wait_lines, compressed):
    anchor, wait = wait_lines
    if compressed:
        path = tmp_path / 'gameplay.jsonl.gz'
        contents = gzip.compress(anchor, mtime=0) + gzip.compress(wait + LEGACY_LINE, mtime=0)
    else:
        path = tmp_path / 'gameplay.jsonl'
        contents = anchor + wait + LEGACY_LINE
    path.write_bytes(contents)

    summary = performance.summarize(path)
    assert summary['records'] == 3
    assert summary['legacy_records'] == 1
    assert summary['instrumented_records'] == 2
    assert summary['calls']['observation'] == {
        'count': 2, 'failed': 1, 'total_ns': 21, 'max_ns': 11, 'mean_ns': 10.5,
    }
    result = _run_command(path)
    assert result.returncode == 0
    assert result.stderr == ''
    assert json.loads(result.stdout) == summary


@pytest.mark.parametrize('error', [EOFError, zlib.error])
def test_gzip_reader_does_not_normalize_errors_in_aggregation(tmp_path, wait_lines, monkeypatch, error):
    path = tmp_path / 'gameplay.jsonl.gz'
    path.write_bytes(gzip.compress(b''.join(wait_lines), mtime=0))

    def fail_validation(row):
        raise error('fixture programming error')

    monkeypatch.setattr(performance, '_validate_performance_record', fail_validation)
    with pytest.raises(error, match='fixture programming error'):
        performance.summarize(path)
