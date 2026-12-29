"""Invalid observation clocks cannot authorize capacity investments."""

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


@pytest.mark.parametrize('missing', [True, False])
def test_only_explicit_zero_starts_a_window(missing):
    data, state = fixture()
    history = CapacityHistory()
    state.tick = 0
    if missing:
        del state.tick
    history.observe(state, data)
    for i in (1, 2):
        state.tick = i * 600
        state.factory['entities'][ROLE]['products_finished'] = 100 + i
        history.observe(state, data)
    evidence = capacity_evidence(state, data, ROLE)
    if missing:
        assert evidence is None
    else:
        assert evidence['first_tick'] == 0


def test_missing_tick_cannot_match_evidence_at_zero():
    data, state = fixture()
    warm(data, state)
    state.tick = state._capacity_evidence['tick'] = 0
    assert capacity_evidence(state, data, ROLE) is not None
    del state.tick
    assert capacity_evidence(state, data, ROLE) is None


def test_missing_tick_interrupts_history():
    data, state = fixture()
    history = warm(data, state)
    del state.tick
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


MISSING = object()


@pytest.mark.parametrize('tick', [*INVALID_TICKS, pytest.param(MISSING, id='missing')])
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
    if tick is MISSING:
        del state.tick
        with pytest.raises(ValueError, match='Invalid observation tick'):
            loop._observe()
        assert not loop._capacity_history.rows
    for i in range(3):
        state.tick = 10 + i * 600
        state.factory['entities'][ROLE]['products_finished'] = 100 + i
        current = loop._observe()
    assert candidate(data, current).steps[0].action == 'factory_place'

    if tick is MISSING:
        del state.tick
    else:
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


@pytest.mark.parametrize('first', [{}, {'tick': 0}], ids=['omitted', 'zero'])
def test_controller_requires_three_timed_payloads_before_placement(tmp_path, first):
    from dataclasses import asdict

    from jev_factorio.controller import HierarchicalLoop
    from jev_factorio.state import GameSnapshot

    data, state = fixture()
    payload = asdict(state)
    del payload['tick']
    payload.update(first)

    class Backend:
        def enable_factory(self):
            return data

        def observe(self):
            return GameSnapshot(**payload)

    loop = HierarchicalLoop(Backend(), policy='deterministic', factory_scheduling='ready-work',
                            checkpoint=str(tmp_path / 'state.json'))
    if 'tick' in first:
        assert loop._observe().tick == 0
        last = 2
    else:
        with pytest.raises(ValueError, match='Invalid observation tick'):
            loop._observe()
        assert not loop._capacity_history.rows
        last = 3

    for i in range(1, last + 1):
        payload['tick'] = 600 * i
        payload['factory']['entities'][ROLE]['products_finished'] = 100 + i
        current = loop._observe()
        action = candidate(data, current).steps[0].action
        assert action == ('factory_place' if i == last else 'factory_wait')


def test_play_api_preserves_missing_tick_and_explicit_zero(tmp_path):
    from jev_factorio.backends.play_api import PlayApiBackend

    backend = PlayApiBackend(str(tmp_path))
    backend.out_dir.mkdir()
    path = backend.out_dir / 'agent-gamestate.json'
    path.write_text('{}')
    assert backend.observe().tick is None
    path.write_text('{"tick": 0}')
    assert backend.observe().tick == 0


@pytest.mark.parametrize('tick', [None, -1, 1.5, 'missing'])
def test_backend_rejection_clears_capacity_proofs_and_requires_new_window(tmp_path, monkeypatch, tick):
    from copy import deepcopy
    from jev_factorio.controller import HierarchicalLoop
    from test_atomic_observation import setup

    data, state = fixture()
    native_backend, _, payload, _ = setup(monkeypatch)

    class Backend:
        reject = False

        def enable_factory(self):
            return data

        def observe(self):
            if self.reject:
                return native_backend.observe()
            return deepcopy(state)

    backend = Backend()
    loop = HierarchicalLoop(backend, policy='deterministic', factory_scheduling='ready-work',
                            checkpoint=str(tmp_path / 'state.json'))
    for i in range(3):
        state.tick = 10 + i * 600
        state.factory['entities'][ROLE]['products_finished'] = 100 + i
        current = loop._observe()
    saved = deepcopy(current)
    assert capacity_evidence(saved, data, ROLE) is not None
    if tick == 'missing':
        del payload['tick']
    else:
        payload['tick'] = tick
    backend.reject = True
    with pytest.raises(ValueError, match='Invalid atomic tick'):
        loop._observe()
    assert not loop._capacity_history.rows and not loop._capacity_history.latest
    assert loop._capacity_history.session is None and loop._capacity_history.last_tick == -1
    assert capacity_evidence(saved, data, ROLE) is None
    backend.reject = False
    for i in range(3, 6):
        state.tick = 10 + i * 600
        state.factory['entities'][ROLE]['products_finished'] = 100 + i
        current = loop._observe()
        assert candidate(data, current).steps[0].action == (
            'factory_place' if i == 5 else 'factory_wait')
    assert capacity_evidence(saved, data, ROLE) is None
