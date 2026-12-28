"""Craft inventory identity through the offline FLE observation paths."""
import pytest

from test_atomic_observation import setup as coherent_setup
from test_observation_inventory_reuse import backend_fixture

MAX_INTEGER = 2**53 - 1


def setup_path(monkeypatch, path, mutate):
    if path == 'coherent':
        backend, _, _, calls = coherent_setup(monkeypatch, craft=True)
    else:
        backend, calls = backend_fixture(monkeypatch, craft=True, consolidated=False)
    wrapper = backend._factory
    original = wrapper.native.observe
    returned = []

    def observe(snapshot):
        snapshot = original(snapshot)
        mutate(snapshot)
        returned.append((snapshot, snapshot.inventory.copy(),
                         getattr(snapshot, '_atomic_inventory_verified', None)))
        return snapshot

    wrapper.native.observe = observe
    return backend, calls, returned


def assert_no_fallback(path, calls):
    if path == 'coherent':
        assert len(calls) == 1
    else:
        assert 'actor_inventory' not in calls


@pytest.mark.parametrize('path', ['legacy', 'coherent'])
@pytest.mark.parametrize('tick', [0, 1, MAX_INTEGER])
@pytest.mark.parametrize('amount', [0, MAX_INTEGER])
def test_valid_identity_and_amount(monkeypatch, path, tick, amount):
    def mutate(snapshot):
        snapshot.tick = tick
        snapshot.factory['craft_job_inventory'] = {'tick': tick, 'items': {'coal': amount}}
        if path == 'coherent':
            snapshot.inventory = {'coal': amount}
            snapshot._coherent_observation_verified = (snapshot.session_id, tick)
    backend, calls, _ = setup_path(monkeypatch, path, mutate)
    state = backend.observe()
    assert state.inventory == {'coal': amount}
    assert state._atomic_inventory_verified == (state.session_id, tick)
    assert_no_fallback(path, calls)


@pytest.mark.parametrize('path', ['legacy', 'coherent'])
@pytest.mark.parametrize('field,tick,evidence_tick', [
    ('evidence', 0, False), ('evidence', 1, True),
    ('evidence', 0, 0.0), ('evidence', 1, 1.0),
    ('snapshot', False, 0), ('snapshot', True, 1),
    ('snapshot', 0.0, 0), ('snapshot', 1.0, 1),
    ('both', -1, -1), ('both', MAX_INTEGER + 1, MAX_INTEGER + 1),
    ('evidence', 1, 0),
])
def test_invalid_tick_rejected_without_inventory_or_fallback(monkeypatch, path, field, tick, evidence_tick):
    def mutate(snapshot):
        snapshot.tick = tick
        snapshot.factory['craft_job_inventory']['tick'] = evidence_tick
    backend, calls, returned = setup_path(monkeypatch, path, mutate)
    with pytest.raises(ValueError, match='atomic crafting inventory'):
        backend.observe()
    snapshot, inventory, marker = returned[0]
    assert snapshot.inventory == inventory
    assert getattr(snapshot, '_atomic_inventory_verified', None) == marker
    assert_no_fallback(path, calls)


@pytest.mark.parametrize('path', ['legacy', 'coherent'])
@pytest.mark.parametrize('amount', [True, False, 0.0, 1.0, -1, MAX_INTEGER + 1])
def test_invalid_amount_rejected_without_inventory_or_fallback(monkeypatch, path, amount):
    def mutate(snapshot):
        snapshot.factory['craft_job_inventory']['items'] = {'coal': amount}
    backend, calls, returned = setup_path(monkeypatch, path, mutate)
    with pytest.raises(ValueError, match='atomic crafting inventory'):
        backend.observe()
    snapshot, inventory, marker = returned[0]
    assert snapshot.inventory == inventory
    assert getattr(snapshot, '_atomic_inventory_verified', None) == marker
    assert_no_fallback(path, calls)


@pytest.mark.parametrize('path', ['legacy', 'coherent'])
def test_empty_lua_map_and_disagreement(monkeypatch, path):
    def empty(snapshot):
        snapshot.factory['craft_job_inventory']['items'] = []
        if path == 'coherent':
            snapshot.inventory = {}
    backend, calls, _ = setup_path(monkeypatch, path, empty)
    assert backend.observe().inventory == {}
    assert_no_fallback(path, calls)


def test_coherent_disagreement_rejected(monkeypatch):
    def mismatch(snapshot):
        snapshot.factory['craft_job_inventory']['items'] = {'coal': 7}
    backend, calls, returned = setup_path(monkeypatch, 'coherent', mismatch)
    with pytest.raises(ValueError, match='disagrees'):
        backend.observe()
    snapshot, inventory, marker = returned[0]
    assert snapshot.inventory == inventory
    assert getattr(snapshot, '_atomic_inventory_verified', None) == marker
    assert_no_fallback('coherent', calls)
