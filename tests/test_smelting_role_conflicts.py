"""Identity checks on accepted native furnace observations."""
from copy import deepcopy

import pytest

from jev_factorio.progress_watch import classify, smelting_sample
from test_progress_smelting import pairs
from test_progress_watch import sample


def foreground(binding, native):
    return sample(session_id=binding['session_id'], at=binding['now'],
                  checkpoint_status='blocked', reason='Candidate evidence insufficient',
                  last_progress_at=binding['now'] - 300, native_smelting=native)


@pytest.mark.parametrize('active,alias', [
    ('iron-plate', 'copper-plate'), ('iron-plate', 'steel-plate'),
])
def test_alias_is_rejected_before_recipe_filtering(active, alias):
    observations = pairs()
    first_obs, first_validation, first_binding = observations[0]
    initial = smelting_sample(first_obs, first_validation, **first_binding)
    first = classify(foreground(first_binding, initial), {}, first_binding['now'],
                     first_binding['session_id'])
    observation, validation, binding = observations[1]
    entities = observation['payload']['snapshot']['factory']['entities']
    entities['recipe:' + alias] = deepcopy(entities['recipe:' + active])
    original = deepcopy(observation)
    with pytest.raises(ValueError, match='furnace'):
        smelting_sample(observation, validation, **binding)
    assert observation == original
    # A refused projection cannot supply smelting credit or reset foreground state.
    result = classify(foreground(binding, None), first, binding['now'], binding['session_id'])
    assert result['status'] == 'blocked' and result['attention']
    for key in ('blocked_since', 'progress_tick', 'last_progress_at'):
        assert result[key] == first[key]


def test_distinct_idle_furnaces_allow_real_progress_without_action_credit():
    states = []
    for observation, validation, binding in pairs():
        native = smelting_sample(observation, validation, **binding)
        states.append(classify(foreground(binding, native), states[-1] if states else {},
                               binding['now'], binding['session_id']))
    first, second = states
    assert first['status'] == 'blocked'
    assert second['status'] == 'smelting' and not second['attention']
    assert second['foreground_status'] == 'blocked'
    for key in ('blocked_since', 'progress_tick', 'last_progress_at'):
        assert second[key] == first[key]


def test_duplicate_idle_registration_is_also_rejected():
    observation, validation, binding = pairs()[0]
    entities = observation['payload']['snapshot']['factory']['entities']
    entities['recipe:steel-plate'] = deepcopy(entities['recipe:copper-plate'])
    with pytest.raises(ValueError, match='furnace'):
        smelting_sample(observation, validation, **binding)


@pytest.mark.parametrize('recipe', ['iron-plate', ''])
def test_oversized_furnace_unit_is_rejected_before_recipe_filtering(recipe):
    observation, validation, binding = pairs()[0]
    furnace = observation['payload']['snapshot']['factory']['entities']['recipe:iron-plate']
    furnace.update(unit_number=2**53, recipe=recipe)
    with pytest.raises(ValueError, match='furnace'):
        smelting_sample(observation, validation, **binding)
