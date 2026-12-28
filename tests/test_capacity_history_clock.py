"""Invalid observation clocks cannot authorize capacity investments."""
from types import SimpleNamespace

import pytest

from jev_factorio.planning.capacity_evidence import CapacityHistory, capacity_evidence
from test_capacity_evidence import ROLE, candidate, fixture, observe, warm


INVALID_TICKS = [None, -1, 0.5, 1210.0, True, False, '1210', float('nan'), float('inf')]


@pytest.mark.parametrize('tick', INVALID_TICKS)
def test_invalid_first_tick_discards_evidence_and_starts_no_history(tick):
    data, state = fixture()
    history = CapacityHistory()
    state.tick = tick
    history.observe(state, data)
    assert not history.rows and not history.latest
    assert capacity_evidence(state, data, ROLE) is None
    for i in range(2):
        observe(history, state, data, i)
        assert capacity_evidence(state, data, ROLE) is None
    observe(history, state, data, 2)
    assert capacity_evidence(state, data, ROLE) is not None


@pytest.mark.parametrize('tick', INVALID_TICKS)
def test_invalid_tick_interrupts_warm_history_and_rebuilds(tick):
    data, state = fixture()
    history = warm(data, state)
    assert candidate(data, state).steps[0].action == 'factory_place'
    state.tick = tick
    history.observe(state, data)
    assert not history.rows and not history.latest
    assert capacity_evidence(state, data, ROLE) is None
    # Restoring the old tick must not revive evidence attached before the interruption.
    state.tick = 1210
    assert capacity_evidence(state, data, ROLE) is None
    for i in range(3, 6):
        observe(history, state, data, i)
        for _ in range(3):
            history.observe(state, data)
        assert len(history.rows[ROLE]) == i - 2
        if i < 5:
            assert capacity_evidence(state, data, ROLE) is None
            assert candidate(data, state).steps[0].action == 'factory_wait'
    assert capacity_evidence(state, data, ROLE)['span_ticks'] == 1200
    assert candidate(data, state).steps[0].action == 'factory_place'


@pytest.mark.parametrize('valid,invalid', [(1210, 1210.0), (1, True), (0, False)])
def test_equal_value_wrong_tick_type_cannot_reuse_captured_evidence(valid, invalid):
    data, state = fixture()
    history = warm(data, state)
    # Change the captured tick to a valid integer for the equality edge cases.
    state.tick = valid
    state._capacity_evidence['tick'] = valid
    assert capacity_evidence(state, data, ROLE) is not None
    state.tick = invalid
    assert capacity_evidence(state, data, ROLE) is None
    state.tick = valid
    state._capacity_evidence['tick'] = invalid
    assert capacity_evidence(state, data, ROLE) is None


def test_fractional_sequence_never_builds_a_window():
    data, state = fixture()
    history = CapacityHistory()
    for i in range(3):
        state.tick = 10.5 + i * 600
        state.factory['entities'][ROLE]['products_finished'] = 100 + i
        history.observe(state, data)
        assert not history.rows
        assert capacity_evidence(state, data, ROLE) is None


def test_missing_tick_interrupts_history():
    data, state = fixture()
    history = warm(data, state)
    state = SimpleNamespace(**{k: v for k, v in vars(state).items() if k != 'tick'})
    history.observe(state, data)
    assert not history.rows and not history.latest
    assert capacity_evidence(state, data, ROLE) is None
    state.tick = 1210
    assert capacity_evidence(state, data, ROLE) is None


@pytest.mark.parametrize('tick', INVALID_TICKS)
def test_invalid_tick_invalidates_proof_on_prior_snapshot_copy(tick):
    from copy import deepcopy

    data, state = fixture()
    history = warm(data, state)
    saved = deepcopy(state)
    assert capacity_evidence(saved, data, ROLE) is not None
    state.tick = tick
    history.observe(state, data)
    assert capacity_evidence(saved, data, ROLE) is None
    for i in range(3, 6):
        observe(history, state, data, i)
    assert capacity_evidence(state, data, ROLE) is not None
    assert capacity_evidence(saved, data, ROLE) is None


@pytest.mark.parametrize('tick', INVALID_TICKS)
def test_controller_rejects_invalid_tick_and_requires_fresh_window(tmp_path, tick):
    from copy import deepcopy
    from jev_factorio.controller import HierarchicalLoop

    data, state = fixture()

    class Backend:
        def enable_factory(self):
            return data

        def observe(self):
            return deepcopy(state)

    loop = HierarchicalLoop(Backend(), policy='deterministic', factory_scheduling='ready-work',
                            checkpoint=str(tmp_path / 'state.json'))
    for i in range(3):
        state.tick = 10 + i * 600
        state.factory['entities'][ROLE]['products_finished'] = 100 + i
        current = loop._observe()
    assert candidate(data, current).steps[0].action == 'factory_place'

    state.tick = tick
    with pytest.raises(ValueError, match='Invalid observation tick'):
        loop._observe()
    assert not loop._capacity_history.rows and not loop._capacity_history.latest
    assert loop._capacity_history.session is None and loop._capacity_history.last_tick == -1
    for i in range(3, 6):
        state.tick = 10 + i * 600
        state.factory['entities'][ROLE]['products_finished'] = 100 + i
        current = loop._observe()
        action = candidate(data, current).steps[0].action
        assert action == ('factory_place' if i == 5 else 'factory_wait')
