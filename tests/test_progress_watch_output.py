"""Bound adapter output and retain separate failure reporting."""
import json
import subprocess
import sys
import time

import pytest

from jev_factorio.progress_watch import run_once


def python(code, *args):
    return [sys.executable, '-c', code, *map(str, args)]


@pytest.fixture
def probe_processes(monkeypatch):
    processes = []
    popen = subprocess.Popen

    def record_process(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(subprocess, 'Popen', record_process)
    return processes


@pytest.mark.parametrize('timeout', [5, None])
def test_exact_limit_and_noisy_stderr(tmp_path, capsys, timeout):
    code = """import json, os, sys, time
sample = dict(session_id='campaign', at=time.time(), progress_tick=1,
              last_progress_at=time.time(), checkpoint_status='running',
              owner_phase='running', owner_alive=True, child_alive=True,
              extra='RAW_PROBE_MARKER')
data = json.dumps(sample).encode()
os.write(2, b'RAW_STDERR_MARKER' * 100000)
os.write(1, data + b' ' * (65536 - len(data)))
"""
    state = run_once(python(code), None, tmp_path, 'campaign', timeout=timeout)
    assert state['status'] == 'progressing'
    assert json.loads((tmp_path / 'status.json').read_text()) == state
    assert state['probe_error'] is None
    assert 'RAW_' not in (tmp_path / 'transitions.jsonl').read_text()
    assert 'RAW_' not in capsys.readouterr().out


def test_overflow_kills_child_before_exit_and_next_poll_succeeds(tmp_path, capsys, probe_processes):
    code = """import os, time
os.write(1, b'RAW_OVERFLOW_MARKER' * 4000)
time.sleep(30)
"""
    start = time.monotonic()
    state = run_once(python(code), None, tmp_path, 'campaign', timeout=4)
    assert time.monotonic() - start < 3
    assert state['probe_error'] == 'ValueError'
    assert len(probe_processes) == 1
    assert probe_processes[0].returncode is not None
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


@pytest.mark.parametrize('timeout', [5, None])
def test_one_byte_over_limit_after_exit(tmp_path, timeout):
    probe = python("import os; os.write(1, b'{}' + b' ' * 65535)")
    assert run_once(probe, None, tmp_path, 'campaign', timeout=timeout)['probe_error'] == 'ValueError'


def test_timeout_reaps_probe_after_stdout_closes(tmp_path, probe_processes):
    probe = python("import os,time; os.close(1); time.sleep(30)")
    assert run_once(probe, None, tmp_path, 'campaign', timeout=0.4)['probe_error'] == 'TimeoutExpired'
    assert len(probe_processes) == 1
    assert probe_processes[0].returncode is not None
