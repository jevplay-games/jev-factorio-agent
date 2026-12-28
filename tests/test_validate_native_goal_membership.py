"""Research timing relies on consistent completion lists in captured observations."""
from copy import deepcopy

import pytest

from jev_factorio.acceptance_capture import capture
from jev_factorio.native_acceptance import analyze, goal_observed
from test_native_acceptance import rewrite, source_files


@pytest.mark.parametrize('value', [
    'automation', 'pre-automation-post', {'automation': True}, None, 42,
    ['automation', 1], ['automation', ''], ['automation', 'automation'],
])
@pytest.mark.parametrize('view', ['top', 'factory'])
def test_malformed_completion_claims_never_shorten_a_trial(tmp_path, value, view):
    args, rows = source_files(tmp_path / 'inputs', span=7200)
    for row in rows:
        for label in ('state', 'after_state'):
            state = row[label]
            if state['tick'] == 0:
                continue
            if view == 'top':
                state['researched'] = deepcopy(value)
            else:
                state.pop('researched')
                state['factory']['researched'] = deepcopy(value)
    rewrite(args, rows)
    capture(**args, environ={})
    report = analyze(args['output'])
    assert report['goal_first_observed_elapsed_ticks'] is None
    assert 'trial_horizon_incomplete' in report['issues']
    assert not report['measurement_checks_passed']


@pytest.mark.parametrize('top,factory', [
    ([], ['automation']), (['automation'], []),
    (['automation', 'logistics'], ['automation']),
    (['automation'], ['automation', 'logistics']),
])
@pytest.mark.parametrize('boundary', ['before', 'after'])
def test_single_conflicting_boundary_invalidates_early_completion(tmp_path, top, factory, boundary):
    args, rows = source_files(tmp_path / 'inputs', span=7200)
    for row in rows:
        for label in ('state', 'after_state'):
            state = row[label]
            if state['tick'] >= 3600:
                state['researched'] = ['automation']
    state = rows[0 if boundary == 'before' else 2]['after_state']
    state['researched'] = top
    state['factory']['researched'] = factory
    rewrite(args, rows)
    capture(**args, environ={})
    report = analyze(args['output'])
    assert report['goal_first_observed_elapsed_ticks'] is None
    assert 'trial_horizon_incomplete' in report['issues']
    assert not report['measurement_checks_passed']


@pytest.mark.parametrize('view', ['top', 'factory', 'both'])
def test_valid_early_completion_is_confirmed_at_later_tick(tmp_path, view):
    args, rows = source_files(tmp_path / 'inputs', span=7200)
    for row in rows:
        for label in ('state', 'after_state'):
            state = row[label]
            completed = ['automation', 'logistics'] if state['tick'] >= 3600 else []
            if view == 'factory':
                state.pop('researched')
            else:
                state['researched'] = completed
            if view != 'top':
                state['factory']['researched'] = list(reversed(completed))
    rewrite(args, rows)
    capture(**args, environ={})
    report = analyze(args['output'])
    assert report['measurement_checks_passed'], report['issues']
    assert report['goal_first_observed_elapsed_ticks'] == 3600
    assert report['goal_confirmation_tick'] == 5400


def test_goal_requires_exact_name_and_a_list():
    assert not goal_observed('research:automation', {'researched': ['automation-2']}, {})
    assert not goal_observed('research:automation', {'researched': 'automation'}, {})
    assert goal_observed('research:automation', {'factory': {'researched': ['automation']}}, {})
