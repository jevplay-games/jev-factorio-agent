"""Aliases beyond the sampling bound must not justify another machine."""
from copy import deepcopy

import pytest

from jev_factorio.planning.capacity_evidence import (
    MAX_PRODUCERS, MAX_SAMPLES, capacity_evidence, expansion_ready,
)
from test_capacity_evidence import ROLE, fixture, observe, warm
from test_factory import machine


def overflow(state):
    # All fillers sort after ROLE; the final alias sorts beyond the cutoff.
    for i in range(MAX_PRODUCERS):
        state.factory['entities'][f'recipe:z{i:03}'] = machine(unit_number=1000 + i)


@pytest.mark.parametrize('prefix', ['recipe', 'capacity'])
def test_overflow_alias_invalidates_observed_window_and_recovers(prefix):
    data, state = fixture()
    history = warm(data, state)
    assert expansion_ready(state, data, ROLE)
    overflow(state)
    # A capacity alias sorts earlier than recipe roles, so use a capacity
    # source in that case and fillers that sort between source and alias.
    if prefix == 'capacity':
        state.factory['entities']['capacity:a'] = state.factory['entities'].pop(ROLE)
        role = 'capacity:a'
        for i in range(MAX_PRODUCERS):
            state.factory['entities'][f'capacity:b{i:03}'] = machine(unit_number=2000+i)
        history = type(history)()
        for i in range(3):
            state.tick = 10 + i * 600
            state.factory['entities'][role]['products_finished'] = 100 + i
            history.observe(state, data)
        assert expansion_ready(state, data, role)
    else:
        role = ROLE
    alias = f'{prefix}:zzzz'
    state.factory['entities'][alias] = deepcopy(state.factory['entities'][role])
    result = history.observe(state, data)
    assert not result['producers'][role]['eligible']
    assert not expansion_ready(state, data, role)
    assert role not in history.rows
    del state.factory['entities'][alias]
    history.observe(state, data)
    assert not expansion_ready(state, data, role)
    for i in (1, 2):
        state.tick += 600
        state.factory['entities'][role]['products_finished'] += 1
        history.observe(state, data)
    assert expansion_ready(state, data, role)
    assert len(history.rows) <= MAX_PRODUCERS
    assert all(len(row) <= MAX_SAMPLES for row in history.rows.values())


def test_same_tick_revalidation_clears_only_affected_history():
    data, state = fixture()
    other = 'recipe:other'
    state.factory['entities'][other] = deepcopy(state.factory['entities'][ROLE])
    state.factory['entities'][other]['unit_number'] = 99
    history = warm(data, state)
    # Advance the second producer in step with the first and warm both.
    for i in range(3, 6):
        state.factory['entities'][other]['products_finished'] = 100 + i
        observe(history, state, data, i)
    assert capacity_evidence(state, data, other)
    assert expansion_ready(state, data, ROLE)
    overflow(state)
    alias = 'recipe:zzzz'
    state.factory['entities'][alias] = deepcopy(state.factory['entities'][ROLE])
    assert not expansion_ready(state, data, ROLE)
    assert capacity_evidence(state, data, other)
    del state.factory['entities'][alias]
    assert not expansion_ready(state, data, ROLE)
    history.observe(state, data)
    assert not expansion_ready(state, data, ROLE)
    assert capacity_evidence(state, data, other)
    for i in range(6, 8):
        state.factory['entities'][other]['products_finished'] = 100 + i
        observe(history, state, data, i)
    assert expansion_ready(state, data, ROLE)
    assert capacity_evidence(state, data, other)


def test_unique_overflow_does_not_disqualify_sampled_unit():
    data, state = fixture()
    history = warm(data, state)
    overflow(state)
    history.observe(state, data)
    assert expansion_ready(state, data, ROLE)
    assert len(history.rows) <= MAX_PRODUCERS


def test_revalidation_invalidates_both_tracked_roles_with_changed_identity():
    data, state = fixture()
    other = 'recipe:other'
    state.factory['entities'][other] = deepcopy(state.factory['entities'][ROLE])
    state.factory['entities'][other]['unit_number'] = 99
    history = warm(data, state)
    for i in range(3, 6):
        state.factory['entities'][other]['products_finished'] = 100 + i
        observe(history, state, data, i)
    assert capacity_evidence(state, data, ROLE)
    assert capacity_evidence(state, data, other)
    state.factory['entities'][other]['unit_number'] = state.factory['entities'][ROLE]['unit_number']
    assert capacity_evidence(state, data, ROLE) is None
    state.factory['entities'][other]['unit_number'] = 99
    assert capacity_evidence(state, data, other) is None
    assert ROLE not in history.rows and other not in history.rows
    history.observe(state, data)
    assert capacity_evidence(state, data, other) is None
    for i in range(6, 8):
        state.factory['entities'][other]['products_finished'] = 100 + i
        observe(history, state, data, i)
    assert capacity_evidence(state, data, ROLE)
    assert capacity_evidence(state, data, other)


@pytest.mark.parametrize('bad_input', [None, {'iron-ore': float('nan')}])
def test_alias_invalidates_even_when_sample_is_unsupported(bad_input):
    data, state = fixture()
    history = warm(data, state)
    producer = state.factory['entities'][ROLE]
    state.factory['entities']['capacity:alias'] = deepcopy(producer)
    producer['input'] = bad_input
    assert capacity_evidence(state, data, ROLE) is None
    producer['input'] = {'iron-ore': 30}
    del state.factory['entities']['capacity:alias']
    assert capacity_evidence(state, data, ROLE) is None
    assert ROLE not in history.rows


def test_alias_on_copy_invalidates_original_proof():
    data, state = fixture()
    history = warm(data, state)
    copied = deepcopy(state)
    copied.factory['entities']['capacity:alias'] = deepcopy(copied.factory['entities'][ROLE])
    assert capacity_evidence(copied, data, ROLE) is None
    assert capacity_evidence(state, data, ROLE) is None
    assert ROLE not in history.rows


@pytest.mark.parametrize('prefix', ['recipe', 'capacity'])
@pytest.mark.parametrize('replacement', [99, None])
def test_moved_sampled_unit_aliased_on_copy_requires_new_window(prefix, replacement):
    data, state = fixture()
    history = warm(data, state)
    assert expansion_ready(state, data, ROLE)
    copied = deepcopy(state)
    producer = copied.factory['entities'][ROLE]
    for index in range(2):
        copied.factory['entities'][f'{prefix}:moved{index}'] = deepcopy(producer)
    if replacement is None:
        del copied.factory['entities'][ROLE]
    else:
        producer['unit_number'] = replacement
    assert capacity_evidence(copied, data, ROLE) is None
    assert not expansion_ready(state, data, ROLE)
    assert ROLE not in history.rows and ROLE not in history.latest
    history.observe(state, data)
    assert not expansion_ready(state, data, ROLE)
    for index in (3, 4):
        observe(history, state, data, index)
    assert expansion_ready(state, data, ROLE)


def test_alias_is_detected_when_sampling_would_raise():
    data, state = fixture()
    history = warm(data, state)
    state.factory['entities']['capacity:alias'] = deepcopy(state.factory['entities'][ROLE])
    state.factory['output_buffers'] = {'sources': {ROLE: {'source_unit': 17, 'state': 'ready', 'chest_role': 'broken'}}}
    state.factory['entities']['broken'] = {'output': None}
    assert capacity_evidence(state, data, ROLE) is None
    state.factory.pop('output_buffers')
    del state.factory['entities']['capacity:alias']
    assert capacity_evidence(state, data, ROLE) is None
    assert ROLE not in history.rows


def test_stale_copy_cannot_clear_newer_history():
    data, state = fixture()
    history = warm(data, state)
    stale = deepcopy(state)
    state.tick += 1
    history.observe(state, data)
    stale.factory['entities']['capacity:alias'] = deepcopy(stale.factory['entities'][ROLE])
    assert capacity_evidence(stale, data, ROLE) is None
    assert capacity_evidence(state, data, ROLE)
    assert ROLE in history.rows
