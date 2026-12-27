"""Bound adapter output and retain separate failure reporting."""
import json
import os
import sys
import time

import pytest

from jev_factorio.progress_watch import run_once


def python(code, *args):
    return [sys.executable, '-c', code, *map(str, args)]


def test_exact_limit_and_noisy_stderr(tmp_path, capsys):
    code = """import json, os, sys, time
sample = dict(session_id='campaign', at=time.time(), progress_tick=1,
              last_progress_at=time.time(), checkpoint_status='running',
              owner_phase='running', owner_alive=True, child_alive=True,
              extra='RAW_PROBE_MARKER')
data = json.dumps(sample).encode()
os.write(2, b'RAW_STDERR_MARKER' * 100000)
os.write(1, data + b' ' * (65536 - len(data)))
"""
    state = run_once(python(code), None, tmp_path, 'campaign', timeout=5)
    assert state['status'] == 'progressing'
    assert state['probe_error'] is None
    assert 'RAW_' not in (tmp_path / 'transitions.jsonl').read_text()
    assert 'RAW_' not in capsys.readouterr().out


def test_overflow_kills_child_before_exit_and_next_poll_succeeds(tmp_path, capsys):
    pidfile = tmp_path / 'pid'
    code = """import os, sys, time
open(sys.argv[1], 'w').write(str(os.getpid()))
os.write(1, b'RAW_OVERFLOW_MARKER' * 4000)
time.sleep(30)
"""
    start = time.monotonic()
    state = run_once(python(code, pidfile), None, tmp_path, 'campaign', timeout=4)
    assert time.monotonic() - start < 3
    assert state['probe_error'] == 'ValueError'
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)
    good = python("import json,time; print(json.dumps(dict(session_id='campaign', at=time.time(), progress_tick=1, last_progress_at=time.time(), checkpoint_status='running', owner_phase='running', owner_alive=True, child_alive=True)))")
    assert run_once(good, None, tmp_path, 'campaign')['status'] == 'progressing'
    assert 'RAW_OVERFLOW_MARKER' not in (tmp_path / 'transitions.jsonl').read_text()
    assert 'RAW_OVERFLOW_MARKER' not in capsys.readouterr().out


@pytest.mark.parametrize('code', [
    "import time; time.sleep(30)",
    "import os,time; os.close(1); time.sleep(30)",
    "import os;\nwhile True: os.write(1, b'x' * 1024)",
])
def test_timeout_or_overflow_cleans_up(tmp_path, code):
    state = run_once(python(code), None, tmp_path, 'campaign', timeout=0.3)
    assert state['probe_error'] in ('TimeoutExpired', 'ValueError')
    assert state['status'] == 'unknown'


def test_display_output_is_discarded_and_errors_are_separate(tmp_path, capsys):
    probe = python("print('{}')")
    display = python("import os,sys; sys.stdin.buffer.read(); os.write(1, b'RAW_DISPLAY' * 200000); os.write(2, b'RAW_DISPLAY' * 200000); sys.exit(3)")
    state = run_once(probe, display, tmp_path, 'campaign', timeout=5)
    assert state['probe_error'] is None
    assert state['display_error'] == 'CalledProcessError'
    assert 'RAW_DISPLAY' not in (tmp_path / 'transitions.jsonl').read_text()
    assert 'RAW_DISPLAY' not in capsys.readouterr().out


def test_display_success_and_timeout(tmp_path):
    probe = python("print('{}')")
    display = python("import sys; sys.stdin.buffer.read(); print('unused')")
    assert run_once(probe, display, tmp_path, 'campaign')['display_error'] is None
    display = python("import sys,time; sys.stdin.buffer.read(); time.sleep(30)")
    state = run_once(probe, display, tmp_path, 'campaign', timeout=0.3)
    assert state['probe_error'] is None
    assert state['display_error'] == 'TimeoutExpired'


def test_one_byte_over_limit_after_exit(tmp_path):
    probe = python("import os; os.write(1, b' ' * 65537)")
    assert run_once(probe, None, tmp_path, 'campaign', timeout=5)['probe_error'] == 'ValueError'


def test_timeout_reaps_probe_after_stdout_closes(tmp_path):
    pidfile = tmp_path / 'pid'
    probe = python("import os,sys,time; open(sys.argv[1], 'w').write(str(os.getpid())); os.close(1); time.sleep(30)", pidfile)
    assert run_once(probe, None, tmp_path, 'campaign', timeout=0.4)['probe_error'] == 'TimeoutExpired'
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)
