"""Publication across the coherent observer and its crafting decorator."""
import pytest

from test_atomic_observation import setup


BACKEND_FIELDS = ('_resources', '_drill', '_bootstrap_output_pending')
NATIVE_FIELDS = ('_coherent_identity', '_coherent_tick', '_coherent_drill')


def saved_fields(backend, native):
    return [(obj, name, name in vars(obj), vars(obj).get(name))
            for obj, names in ((backend, BACKEND_FIELDS), (native, NATIVE_FIELDS))
            for name in names]


def assert_restored(saved):
    for obj, name, present, value in saved:
        assert (name in vars(obj)) == present
        if present:
            assert vars(obj)[name] is value


def advance(payload):
    payload['tick'] = payload['controls']['tick'] = payload['factory']['tick'] = 11
    payload['factory']['craft_job_inventory']['tick'] = 11
    payload['targets'] = {'coal': {'name': 'coal', 'surface_index': 1,
                                   'position': {'x': 8, 'y': 4}}}
    payload['bootstrap'] = {
        'query_limit': 129, 'placed_entities': ['burner-mining-drill'],
        'drill': {'name': 'burner-mining-drill', 'unit_number': 51,
                  'position': {'x': 0, 'y': 0}, 'drop_position': {'x': 2, 'y': 0},
                  'status': 'working', 'fuel': {'coal': 3}},
        'output_connected': False, 'iron_ore_collected': 0}


def reject(payload, kind):
    if kind == 'conflict':
        payload['factory']['craft_job_inventory']['items']['coal'] = 7
    elif kind == 'missing':
        del payload['factory']['craft_job_inventory']
    else:
        payload['factory']['craft_job_inventory']['tick'] -= 1


@pytest.mark.parametrize('kind', ['conflict', 'missing', 'tick'])
@pytest.mark.parametrize('first', [True, False])
def test_rejected_craft_observation_restores_publication(monkeypatch, kind, first):
    backend, native, payload, calls = setup(monkeypatch, craft=True)
    if not first:
        accepted = backend.observe()
        assert accepted.tick == 10
        advance(payload)
    prior = saved_fields(backend, native)
    evidence = dict(payload['factory']['craft_job_inventory'])
    evidence['items'] = dict(evidence['items'])
    reject(payload, kind)

    with pytest.raises(ValueError, match='inventory'):
        backend.observe()
    assert_restored(prior)
    assert backend.last_observation_profile is not None
    assert len(calls) == (1 if first else 2)

    payload['factory']['craft_job_inventory'] = evidence
    accepted = backend.observe()
    assert accepted.tick == (10 if first else 11)
    assert len(calls) == (2 if first else 3)
    if not first:
        assert backend._drill.unit_number == 51
        assert backend._resources['coal'].x == 8


@pytest.mark.parametrize('marker', ['_coherent_observation_verified', '_atomic_inventory_verified'])
def test_final_verification_failure_restores_publication(monkeypatch, marker):
    backend, native, payload, calls = setup(monkeypatch, craft=True)
    backend.observe()
    advance(payload)
    prior = saved_fields(backend, native)
    original = backend._factory.observe

    def invalidate(snapshot):
        snapshot = original(snapshot)
        delattr(snapshot, marker)
        return snapshot

    monkeypatch.setattr(backend._factory, 'observe', invalidate)
    with pytest.raises(ValueError, match='provider did not validate'):
        backend.observe()
    assert_restored(prior)
    assert len(calls) == 2
    monkeypatch.setattr(backend._factory, 'observe', original)
    assert backend.observe().tick == 11
    assert len(calls) == 3


def test_pending_journal_is_restored_after_craft_failure(monkeypatch, tmp_path):
    from test_bootstrap_output_atomic import prepared

    backend, native, payload, calls = prepared(monkeypatch, tmp_path)
    backend.observe()
    assert backend._bootstrap_output_pending is False
    prior = saved_fields(backend, native)
    sidecar = payload['_bootstrap_output_payload']
    sidecar['native_pending'] = sidecar['output']['native_pending'] = True
    payload['factory']['craft_job_inventory']['items']['coal'] = 7
    with pytest.raises(ValueError, match='disagrees'):
        backend.observe()
    assert_restored(prior)
    assert backend.last_observation_profile['cache']['misses'] == 5
    payload['factory']['craft_job_inventory']['items']['coal'] = 8
    backend.observe()
    assert backend._bootstrap_output_pending is True
    assert len(calls) == 3


def test_decorator_exception_is_preserved(monkeypatch):
    backend, native, payload, calls = setup(monkeypatch, craft=True)
    backend.observe()
    prior = saved_fields(backend, native)
    original = backend._factory.observe
    error = RuntimeError('decorator failure')

    def fail(snapshot):
        original(snapshot)
        raise error

    monkeypatch.setattr(backend._factory, 'observe', fail)
    with pytest.raises(RuntimeError) as caught:
        backend.observe()
    assert caught.value is error
    assert_restored(prior)
    assert len(calls) == 2


def test_rejected_first_player_restores_publication_before_rebinding(monkeypatch):
    backend, native, payload, calls = setup(monkeypatch, craft=True)
    prior = saved_fields(backend, native)
    runtime = payload['factory']['acceptance_runtime']
    runtime['player_index'] = 7
    payload['factory']['craft_job_inventory']['items']['coal'] = 7

    with pytest.raises(ValueError, match='inventory'):
        backend.observe()
    assert_restored(prior)
    assert getattr(native, '_coherent_player_index', None) is None

    payload['factory']['craft_job_inventory']['items']['coal'] = 8
    runtime['player_index'] = 8
    backend.observe()
    assert native._coherent_player_index == 8
    assert len(calls) == 2
