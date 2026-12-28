"""Synthetic native-shaped capture and research progress regression tests."""
from pathlib import Path

import pytest

from jev_factorio.acceptance_capture import capture
from jev_factorio.native_acceptance import analyze, experiment
from test_native_acceptance import rewrite, source_files


ABSENT = object()


def report(tmp_path, start=0.1, end=0.8, start_topic='automation', end_topic='automation', complete=False, confirm=True):
    args, rows = source_files(tmp_path / 'inputs', span=5400)
    first, last = rows[0]['state']['factory'], rows[-1]['after_state']['factory']
    for factory, value, topic in ((first, start, start_topic), (last, end, end_topic)):
        if value is ABSENT:
            factory.pop('research_progress', None)
        else:
            factory['research_progress'] = value
        if topic is ABSENT:
            factory.pop('research', None)
        else:
            factory['research'] = topic
    if complete:
        if confirm:
            rows[-3]['after_state']['researched'] = ['automation']
            rows[-2]['state']['researched'] = ['automation']
            rows[-2]['after_state']['researched'] = ['automation']
            rows[-1]['state']['researched'] = ['automation']
            rows[-1]['after_state']['researched'] = ['automation']
        else:
            rows[-2]['after_state']['researched'] = ['automation']
    rewrite(args, rows)
    capture(**args, environ={})
    return analyze(args['output'])


@pytest.mark.parametrize('value', [ABSENT, None, True, False, -0.01, 1.01, '0.2'])
@pytest.mark.parametrize('side', ['start', 'end'])
def test_invalid_fraction_is_unknown(tmp_path, value, side):
    result = report(tmp_path, **{side: value})
    assert result['goal_progress_delta'] is None
    assert result['goal_first_observed_elapsed_ticks'] is None
    assert result['native_acceptance'] == 'not_accepted'
    assert result['deployment_authorized'] is False
    assert result['outstanding_review_gates']


@pytest.mark.parametrize('side', ['start_topic', 'end_topic'])
@pytest.mark.parametrize('topic', [ABSENT, None, 'other'])
def test_unbound_topic_is_unknown(tmp_path, side, topic):
    assert report(tmp_path, **{side: topic})['goal_progress_delta'] is None


@pytest.mark.parametrize(('start', 'end', 'expected'), [(0, 1, 1), (1, 0, -1), (0.1, 0.8, 0.7)])
def test_valid_fraction_boundaries_and_existing_delta(tmp_path, start, end, expected):
    assert report(tmp_path, start, end)['goal_progress_delta'] == pytest.approx(expected)


@pytest.mark.parametrize(('start', 'topic', 'expected'), [(0.25, 'automation', 0.75), (ABSENT, 'automation', None), (True, 'automation', None), (0.25, 'other', None)])
def test_confirmed_completion_is_independent_of_start_fraction(tmp_path, start, topic, expected):
    result = report(tmp_path, start=start, start_topic=topic, end_topic='other', complete=True)
    assert result['goal_first_observed_elapsed_ticks'] is not None
    assert result['goal_confirmation_tick'] is not None
    assert result['goal_progress_delta'] == expected


def test_unconfirmed_completion_does_not_earn_credit(tmp_path):
    result = report(tmp_path, end_topic='other', complete=True, confirm=False)
    assert result['goal_first_observed_elapsed_ticks'] is None
    assert 'goal_confirmation_missing' in result['issues']
    assert result['goal_progress_delta'] is None


def test_unknown_progress_fails_real_pair_comparison(tmp_path):
    paths = []
    for arm in ('baseline', 'treatment'):
        args, rows = source_files(tmp_path / arm, trial_id=arm, arm=arm)
        rows[0]['state']['factory'].pop('research_progress')
        rewrite(args, rows)
        capture(**args, environ={})
        paths.append(Path(args['output']))
    result = experiment(paths, 'automation-science-pack')
    assert all(r['goal_progress_delta'] is None for r in result['trials'])
    assert 'goal_progress_not_demonstrated' in result['pairs'][0]['issues']
    assert not result['pairs'][0]['passed']
    assert result['deployment_authorized'] is False


@pytest.mark.parametrize('value', [b'NaN', b'Infinity', b'-Infinity', b'1e999'])
def test_nonfinite_json_is_rejected_by_capture(tmp_path, value):
    args, rows = source_files(tmp_path / 'inputs', span=5400)
    rows[0]['state']['factory']['research_progress'] = 0.123456789
    rewrite(args, rows)
    args['gameplay'].write_bytes(args['gameplay'].read_bytes().replace(b'0.123456789', value, 1))
    with pytest.raises(ValueError):
        capture(**args, environ={})
    assert not args['output'].exists()
