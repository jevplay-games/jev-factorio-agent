"""Selected controller attempts cannot finish after their observation."""
from copy import deepcopy
from dataclasses import replace

import pytest

from jev_factorio.planning.coal_current_evidence import (
    bound_manual_cycle_attempts, decoded_gather_work,
)
from test_coal_current_evidence import gathered_fixture, manual_cycle_fixture


def selected(memory, receipt):
    return next(row for row in memory.attempt_outcomes if row['receipt'] == receipt)


@pytest.mark.parametrize('offset', [0, 1])
def test_gather_completion_observation_boundary(offset):
    native, snapshot, memory, journal, attempt_id = gathered_fixture()
    selected(memory, journal['receipt'])['finished_tick'] = snapshot.tick + offset
    before = deepcopy(memory.attempt_outcomes)
    if offset:
        with pytest.raises(ValueError):
            decoded_gather_work(native, snapshot, memory, journal, attempt_id)
    else:
        result = decoded_gather_work(native, snapshot, memory, journal, attempt_id)
        assert result['reported_actor_busy_ticks'] == 17
        assert result['mutation_authorized'] is False
    assert memory.attempt_outcomes == before


@pytest.mark.parametrize('target', ['gather', 'delivery-0', 'delivery-1'])
@pytest.mark.parametrize('offset', [0, 1])
def test_manual_cycle_each_completion_observation_boundary(target, offset):
    native, snapshot, memory, gather, deliveries = manual_cycle_fixture()
    assert len(deliveries) == 2
    receipt = gather if target == 'gather' else deliveries[int(target[-1])]
    selected(memory, receipt)['finished_tick'] = snapshot.tick + offset
    before = deepcopy(memory.attempt_outcomes)
    if offset:
        with pytest.raises(ValueError):
            bound_manual_cycle_attempts(native, snapshot, memory, gather, deliveries)
    else:
        result = bound_manual_cycle_attempts(native, snapshot, memory, gather, deliveries)
        assert result['reported_actor_busy_ticks'] == 6
        assert result['mutation_authorized'] is False
    assert memory.attempt_outcomes == before


@pytest.mark.parametrize('join', ['gather', 'manual'])
@pytest.mark.parametrize('invalid_tick', [True, 10000.0, None, -1])
@pytest.mark.parametrize('side', ['snapshot', 'native', 'both'])
def test_observation_ticks_must_be_integers(join, invalid_tick, side):
    if join == 'gather':
        native, snapshot, memory, journal, attempt_id = gathered_fixture()
        call = lambda n: decoded_gather_work(n, snapshot, memory, journal, attempt_id)
    else:
        native, snapshot, memory, gather, deliveries = manual_cycle_fixture()
        call = lambda n: bound_manual_cycle_attempts(n, snapshot, memory, gather, deliveries)
    if side in ('snapshot', 'both'):
        snapshot.tick = invalid_tick
    if side in ('native', 'both'):
        native = replace(native, epoch=replace(native.epoch, tick=invalid_tick))
    before = deepcopy(memory.attempt_outcomes)
    with pytest.raises(ValueError):
        call(native)
    assert memory.attempt_outcomes == before


@pytest.mark.parametrize('join', ['gather', 'manual'])
def test_unrelated_future_attempt_is_untouched(join):
    if join == 'gather':
        native, snapshot, memory, journal, attempt_id = gathered_fixture()
        call = lambda: decoded_gather_work(native, snapshot, memory, journal, attempt_id)
        unrelated = memory.attempt_outcomes[0]
        busy = 17
    else:
        native, snapshot, memory, gather, deliveries = manual_cycle_fixture()
        call = lambda: bound_manual_cycle_attempts(native, snapshot, memory, gather, deliveries)
        unrelated = deepcopy(memory.attempt_outcomes[0])
        unrelated.update(id='d' * 32, receipt='unrelated')
        memory.attempt_outcomes.append(unrelated)
        busy = 6
    unrelated['finished_tick'] = snapshot.tick + 1
    before = deepcopy(memory.attempt_outcomes)
    result = call()
    assert result['reported_actor_busy_ticks'] == busy
    assert result['mutation_authorized'] is False
    assert memory.attempt_outcomes == before
