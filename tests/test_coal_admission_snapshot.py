"""Offline observation-local economic admission; no native qualification claimed."""
from copy import deepcopy
from dataclasses import asdict
import gc
import weakref

import pytest

from jev_factorio.backends.coal_supply import CoalSupplyFactory
from jev_factorio.planning import coal_admission, coal_funding
from jev_factorio.planning.coal_supply import candidates
from test_coal_admission_boundaries import carried_backend
from test_coal_kit_funding import controller


class CountedProjection(CoalSupplyFactory):
    def __init__(self):
        self.calls = 0
        self.fail = False

    def economic_projection_v7(self, snapshot, memory):
        self.calls += 1
        if self.fail:
            raise ValueError('projection unavailable')
        return {'eligible': snapshot.factory['synthetic_economics']}


@pytest.fixture
def scenario(tmp_path, monkeypatch):
    backend = carried_backend(2)
    backend.state.factory['synthetic_economics'] = True
    loop = controller(backend, tmp_path, coal_economic_admission=True)
    adapter = CountedProjection()
    backend._factory = adapter
    monkeypatch.setattr(coal_funding, 'candidate', lambda *args, **kwargs: (None, {}))
    monkeypatch.setattr(coal_funding, 'project_setup_cost_estimate', lambda *args: 0)
    monkeypatch.setattr(coal_admission, 'evaluate',
                        lambda snapshot, memory, catalog, projection: {'eligible': projection['eligible']})
    return backend, loop, adapter


@pytest.mark.parametrize('reuse', [False, True])
@pytest.mark.parametrize('first', [False, True])
def test_same_tick_observations_recompute_changed_evidence(scenario, reuse, first):
    backend, loop, adapter = scenario
    if reuse:
        backend.observe = lambda: backend.state
    backend.state.factory['synthetic_economics'] = first
    old = loop._observe()
    assert loop._coal_admission_allows_start(old) is first
    assert loop._coal_admission_allows_start(old) is first
    assert adapter.calls == 1
    backend.state.factory['synthetic_economics'] = not first
    current = loop._observe()
    assert (current is old) is reuse
    assert current.tick == old.tick
    assert loop._coal_admission_allows_start(current) is (not first)
    assert loop._coal_admission_allows_start(current) is (not first)
    assert adapter.calls == 2


def test_distinct_equal_object_never_reuses_cached_decision(scenario):
    backend, loop, adapter = scenario
    snapshot = loop._observe()
    assert loop._coal_admission_allows_start(snapshot)
    other = deepcopy(snapshot)
    other.factory['synthetic_economics'] = False
    assert not loop._coal_admission_allows_start(other)
    assert adapter.calls == 2


def test_cached_observation_retains_identity_until_refresh(scenario):
    backend, loop, adapter = scenario
    snapshot = loop._observe()
    assert loop._coal_admission_allows_start(snapshot)
    reference = weakref.ref(snapshot)
    del snapshot
    gc.collect()
    assert reference() is not None
    loop._observe()
    gc.collect()
    assert reference() is None


def test_failed_refresh_cannot_reuse_positive_for_new_payment(scenario):
    backend, loop, adapter = scenario
    snapshot = loop._observe()
    plan = candidates(snapshot, loop.memory.active_goal)[0]
    assert loop._coal_admission_allows_start(snapshot)
    before = asdict(loop.memory)
    stock = deepcopy(backend.state.inventory)
    def fail():
        raise ValueError('observation failed')
    backend.before_observe = fail
    with pytest.raises(ValueError, match='observation failed'):
        loop._observe()
    assert not loop._coal_admission_allows_start(snapshot)
    assert not loop._step_allowed(plan.steps[0], snapshot)
    assert not loop._investment_step_allowed(plan, plan.steps[0], snapshot)
    with pytest.raises(ValueError, match='economic admission'):
        loop._commit_solid(plan, snapshot)
    assert asdict(loop.memory) == before
    assert backend.state.inventory == stock and not backend.calls
    backend.before_observe = lambda: None
    fresh = loop._observe()
    assert loop._coal_admission_allows_start(fresh)
    assert adapter.calls == 2


def test_failed_projection_cannot_reuse_positive(scenario):
    backend, loop, adapter = scenario
    snapshot = loop._observe()
    assert loop._coal_admission_allows_start(snapshot)
    adapter.fail = True
    fresh = loop._observe()
    assert not loop._coal_admission_allows_start(fresh)
    assert loop._coal_admission_evidence['eligible'] is False
    assert adapter.calls == 2
