"""Synthetic captures exercise controller status independently of trial goals."""
import pytest

from jev_factorio.acceptance_capture import capture
from jev_factorio.acceptance_io import canonical, load_json
from jev_factorio.native_acceptance import analyze, experiment
from test_native_acceptance import rewrite, source_files


def make_capture(root, *, trial_id='trial1', arm='baseline', change=None, final_status='running'):
    args, rows = source_files(root, trial_id=trial_id, arm=arm)
    if change:
        change(rows)
    final = load_json(args['final_checkpoint'].read_bytes())
    final['status'] = final_status
    args['final_checkpoint'].write_bytes(canonical(final))
    rewrite(args, rows)
    capture(**args, environ={})
    return args['output']


def set_status(rows, status):
    rows[1]['status'] = status


def remove_status(rows):
    rows[1].pop('status')


@pytest.mark.parametrize('change', [remove_status] + [
    lambda rows, status=status: set_status(rows, status)
    for status in ('unknown', 'blocked', 'uncertain', None, 4, [], {})
])
def test_invalid_intermediate_status_is_ineligible(tmp_path, change):
    bundle = make_capture(tmp_path / 'inputs', change=change)
    report = analyze(bundle)
    assert not report['measurement_checks_passed']
    assert 'invalid_controller_status' in report['issues']


def test_running_after_completion_is_ineligible(tmp_path):
    bundle = make_capture(tmp_path / 'inputs', change=lambda rows: set_status(rows, 'completed'))
    report = analyze(bundle)
    assert not report['measurement_checks_passed']
    assert 'record_after_controller_completion' in report['issues']


def test_repeated_completion_is_ineligible(tmp_path):
    def change(rows):
        rows[-2]['status'] = rows[-1]['status'] = 'completed'
    bundle = make_capture(tmp_path / 'inputs', change=change, final_status='completed')
    report = analyze(bundle)
    assert not report['measurement_checks_passed']
    assert 'record_after_controller_completion' in report['issues']


@pytest.mark.parametrize('record_status,checkpoint_status', [('running', 'completed'), ('completed', 'running')])
def test_last_record_must_agree_with_checkpoint(tmp_path, record_status, checkpoint_status):
    bundle = make_capture(tmp_path / 'inputs', change=lambda rows: rows[-1].update(status=record_status),
                          final_status=checkpoint_status)
    report = analyze(bundle)
    assert not report['measurement_checks_passed']
    assert 'final_controller_status_mismatch' in report['issues']


@pytest.mark.parametrize('status', ['running', 'completed'])
def test_valid_status_history_is_eligible(tmp_path, status):
    bundle = make_capture(tmp_path / 'inputs', change=lambda rows: rows[-1].update(status=status),
                          final_status=status)
    report = analyze(bundle)
    assert report['measurement_checks_passed'], report['issues']


def test_intermediate_goal_does_not_mean_controller_completed(tmp_path):
    def change(rows):
        for row in rows[1:]:
            row['state']['researched'] = ['automation']
            row['after_state']['researched'] = ['automation']
    bundle = make_capture(tmp_path / 'inputs', change=change)
    report = analyze(bundle)
    assert report['measurement_checks_passed'], report['issues']
    assert report['goal_first_observed_elapsed_ticks'] is not None


@pytest.mark.parametrize('damaged_arm', ['baseline', 'treatment'])
def test_damaged_pair_arm_cannot_qualify(tmp_path, damaged_arm):
    paths = [make_capture(tmp_path / arm, trial_id=arm, arm=arm,
                          change=remove_status if arm == damaged_arm else None)
             for arm in ('baseline', 'treatment')]
    report = experiment(paths, 'automation-science-pack')
    assert 'ineligible_pair_arm' in report['pairs'][0]['issues']
    assert not report['pairs'][0]['passed']
    assert not report['measurement_checks_passed']


def test_initial_checkpoint_must_be_running(tmp_path):
    args, _ = source_files(tmp_path / 'inputs')
    initial = load_json(args['initial_checkpoint'].read_bytes())
    initial['status'] = 'completed'
    args['initial_checkpoint'].write_bytes(canonical(initial))
    with pytest.raises(ValueError):
        capture(**args, environ={})
    assert not args['output'].exists()
