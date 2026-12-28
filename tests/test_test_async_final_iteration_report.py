"""Exercise async CLI iteration timing and its setup diagnostic boundary."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from jev_factorio.iteration_timing import validate_timing


SECRETS = {
    'TYPESAFE_API_KEY': 'typesafe-credential-sentinel',
    'CLOUDFLARE_API_TOKEN': 'cloudflare-token-sentinel',
    'CLOUDFLARE_ACCOUNT_ID': 'cloudflare-account-sentinel',
}


def run_async_cli(tmp_path, steps, *, setup_timing):
    setup = tmp_path / 'private-setup.json'
    gameplay = tmp_path / 'private-gameplay.jsonl'
    checkpoint = tmp_path / 'private-checkpoint.json'
    env = {**os.environ, **SECRETS,
           'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')}
    args = [
        sys.executable, '-m', 'jev_factorio', '--backend', 'mock',
        '--controller', 'hierarchical', '--target', 'bootstrap_mining',
        '--async-decisions', '--checkpoint', str(checkpoint), '--mock-model',
        '--factory-scheduling', 'ready-work', '--tick-seconds', '0',
        '--steps', str(steps), '--log-file', str(gameplay),
    ]
    if setup_timing:
        args.extend(['--setup-timing-file', str(setup)])
    proc = subprocess.run(args, cwd=tmp_path, env=env, capture_output=True,
                          text=True, timeout=30)
    records = ([json.loads(line) for line in gameplay.read_text().splitlines()]
               if gameplay.exists() else [])
    diagnostic = setup.read_text() if setup.exists() else None
    if diagnostic is not None:
        for private in (str(tmp_path), str(setup), str(gameplay), str(checkpoint),
                        *SECRETS.values()):
            assert private not in diagnostic
    return proc, records, json.loads(diagnostic) if diagnostic is not None else None


def test_async_one_step_setup_reports_final_iteration_once(tmp_path):
    proc, records, setup = run_async_cli(tmp_path, 1, setup_timing=True)
    assert proc.returncode == 0, proc.stderr
    assert setup['status'] == 'complete'
    assert len(records) == 1
    assert 'previous_iteration_timing' not in records[0]
    final = validate_timing(setup['final_iteration'])
    assert final['iteration_index'] == 1
    assert final['status'] == 'returned'
    # The validator accepts a complete partition or unknown clock data if the
    # worker crosses clock boundaries; it checks reconciliation in either case.
    gap = final['gap']
    assert gap['complete'] is False
    assert all(gap[key] is None for key in
               ('total_ns', 'intentional_sleep_ns', 'other_gap_ns'))


def test_async_gameplay_prior_iterations_remain_ordered(tmp_path):
    proc, records, setup = run_async_cli(tmp_path, 3, setup_timing=False)
    assert proc.returncode == 0, proc.stderr
    assert setup is None
    assert len(records) == 3
    assert 'previous_iteration_timing' not in records[0]
    previous = [validate_timing(record['previous_iteration_timing'])
                for record in records[1:]]
    assert [item['iteration_index'] for item in previous] == [1, 2]
    for item in previous:
        assert item['gap']['complete'] is False


def test_async_zero_steps_produces_no_gameplay(tmp_path):
    proc, records, setup = run_async_cli(tmp_path, 0, setup_timing=False)
    assert proc.returncode == 0, proc.stderr
    assert records == []
    assert setup is None


@pytest.mark.parametrize('steps', [0, 3])
def test_setup_timing_rejects_other_step_counts_before_output(tmp_path, steps):
    proc, records, setup = run_async_cli(tmp_path, steps, setup_timing=True)
    assert proc.returncode != 0
    assert '--setup-timing-file requires one hierarchical step' in proc.stderr
    assert records == []
    assert setup is None
    assert not (tmp_path / 'private-checkpoint.json').exists()
