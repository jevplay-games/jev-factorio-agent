
import pytest

from jev_factorio import provider_decision_wal as module
from jev_factorio.provider_decision_wal import (
    ProviderDecisionIdentity, ProviderDecisionWAL, RESPONSE_RECEIVED,
    WALCapacityError, WALIdentityConflict,
)


def identity(actor):
    return ProviderDecisionIdentity('session', actor, 'observation', 'decision',
                                    'mock', 'model', 'request-' + actor)


REQUEST = {'question': 'hello'}
COOLDOWN = {'received_at': 1.2345678901234567e-308,
            'retry_after_seconds': 1.2345678901234567e-308}


def fail(wal, actor):
    return wal.record_error(identity(actor), REQUEST, 'authentication_authorization',
                            RESPONSE_RECEIVED, cooldown=COOLDOWN, http_status=599)


def test_dispatch_exact_failure_boundary_and_reopen(tmp_path, monkeypatch):
    reference = ProviderDecisionWAL.initialize(tmp_path / 'reference')
    reference.reserve(identity('a'), REQUEST)
    reference.mark_may_have_been_sent(identity('a'), REQUEST)
    fail(reference, 'a')
    boundary = (tmp_path / 'reference').stat().st_size

    path = tmp_path / 'ledger'
    wal = ProviderDecisionWAL.initialize(path)
    wal.reserve(identity('a'), REQUEST)
    before = path.read_bytes()
    monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', boundary - 1)
    sends = []
    with pytest.raises(WALCapacityError):
        wal.mark_may_have_been_sent(identity('a'), REQUEST)
        sends.append(1)
    assert sends == []
    assert path.read_bytes() == before
    assert ProviderDecisionWAL(path).inspect(identity('a'), REQUEST).state == 'reserved'
    monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', boundary)
    wal.mark_may_have_been_sent(identity('a'), REQUEST)
    reopened = ProviderDecisionWAL(path)
    assert fail(reopened, 'a').state == 'failed'
    durable = path.read_bytes()
    assert fail(reopened, 'a').state == 'failed'
    assert path.read_bytes() == durable
    with pytest.raises(WALIdentityConflict):
        reopened.record_error(identity('a'), REQUEST, 'rate_limit', RESPONSE_RECEIVED)


def test_later_writes_preserve_outstanding_failure_capacity(tmp_path, monkeypatch):
    path = tmp_path / 'ledger'
    wal = ProviderDecisionWAL.initialize(path)
    wal.reserve(identity('a'), REQUEST)
    wal.mark_may_have_been_sent(identity('a'), REQUEST)
    # Determine the actual on-disk size needed for the pending failure.
    fail(wal, 'a')
    failure_size = path.stat().st_size
    path2 = tmp_path / 'ledger2'
    wal2 = ProviderDecisionWAL.initialize(path2)
    wal2.reserve(identity('a'), REQUEST)
    wal2.mark_may_have_been_sent(identity('a'), REQUEST)
    before = path2.read_bytes()
    monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', failure_size)
    with pytest.raises(WALCapacityError):
        wal2.reserve(identity('b'), REQUEST)
    assert path2.read_bytes() == before
    assert fail(ProviderDecisionWAL(path2), 'a').state == 'failed'


def test_non_ascii_identifiers_are_rejected_by_existing_schema():
    with pytest.raises(ValueError):
        identity('é')


def test_two_dispatches_reserve_both_failures(tmp_path, monkeypatch):
    reference = ProviderDecisionWAL.initialize(tmp_path / 'reference-two')
    for actor in ('a', 'b'):
        reference.reserve(identity(actor), REQUEST)
    for actor in ('a', 'b'):
        reference.mark_may_have_been_sent(identity(actor), REQUEST)
    for actor in ('a', 'b'):
        fail(reference, actor)
    boundary = (tmp_path / 'reference-two').stat().st_size

    path = tmp_path / 'two'
    wal = ProviderDecisionWAL.initialize(path)
    for actor in ('a', 'b'):
        wal.reserve(identity(actor), REQUEST)
    wal.mark_may_have_been_sent(identity('a'), REQUEST)
    before = path.read_bytes()
    monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', boundary - 1)
    with pytest.raises(WALCapacityError):
        wal.mark_may_have_been_sent(identity('b'), REQUEST)
    assert path.read_bytes() == before
    monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', boundary)
    wal.mark_may_have_been_sent(identity('b'), REQUEST)
    reopened = ProviderDecisionWAL(path)
    assert fail(reopened, 'b').state == 'failed'
    assert fail(reopened, 'a').state == 'failed'


def test_unicode_response_write_cannot_spend_other_actor_failure_space(tmp_path, monkeypatch):
    path = tmp_path / 'unicode'
    wal = ProviderDecisionWAL.initialize(path)
    for actor in ('a', 'b'):
        wal.reserve(identity(actor), REQUEST)
        wal.mark_may_have_been_sent(identity(actor), REQUEST)
    before = path.read_bytes()
    fail(wal, 'a')
    fail(wal, 'b')
    boundary = path.stat().st_size
    path.write_bytes(before)
    # A real file's JSON uses ASCII escapes, which cost more than UTF-8.
    monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', boundary)
    result = {'answers': {'é': '界' * 100}, 'usage': {},
              'requested_model': 'model', 'resolved_model': None}
    with pytest.raises(WALCapacityError):
        wal.save_response(identity('b'), REQUEST, result)
    assert path.read_bytes() == before
    assert fail(ProviderDecisionWAL(path), 'a').state == 'failed'


def test_projection_includes_sequence_digit_growth(tmp_path, monkeypatch):
    def prepare(path):
        wal = ProviderDecisionWAL.initialize(path)
        for actor in ('old1', 'old2', 'old3'):
            wal.reserve(identity(actor), REQUEST)
            wal.record_error(identity(actor), REQUEST, 'local_admission', module.NOT_SENT)
        wal.reserve(identity('a'), REQUEST)  # sequence 7
        wal.mark_may_have_been_sent(identity('a'), REQUEST)  # sequence 8
        wal.reserve(identity('b'), REQUEST)  # sequence 9
        return wal

    reference_path = tmp_path / 'sequence-reference'
    reference = prepare(reference_path)
    fail(reference, 'a')  # sequence 10
    boundary = reference_path.stat().st_size
    path = tmp_path / 'sequence'
    wal = prepare(path)
    monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', boundary - 1)
    before = path.read_bytes()
    # A further write must account for sequence 10 in the reserved failure.
    with pytest.raises(WALCapacityError):
        wal.record_error(identity('b'), REQUEST, 'local_admission', module.NOT_SENT)
    assert path.read_bytes() == before
    monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', boundary)
    assert fail(ProviderDecisionWAL(path), 'a').state == 'failed'


def test_capacity_refusal_never_enters_http_transport(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from jev_factorio.async_provider import RequestIdentity
    from jev_factorio.jev_client import AsyncJevClient
    from jev_factorio.provider_health import ProviderCircuit

    calls = []
    state = {'tick': 1}
    questions = {'ready': {'type': 'choice', 'criteria': {'yes': 'ready'}}}
    request_identity = RequestIdentity(session_id='session', actor_id='actor',
                                       observation_id='observation', decision_id='decision',
                                       request_id='request')

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={}, request=request)

    async def exercise():
        client = AsyncJevClient(api_key='offline', transport=httpx.MockTransport(handler))
        circuit = ProviderCircuit(client, tmp_path / 'health')
        wal = ProviderDecisionWAL.initialize(tmp_path / 'http-wal')
        lease = circuit.prepare_decision_lease(wal, state, questions, identity=request_identity)
        lease.reserve()
        before = wal.path.read_bytes()
        monkeypatch.setattr(module, 'MAX_LEDGER_BYTES', len(before) + 350)
        try:
            with pytest.raises(WALCapacityError):
                await circuit.evaluate_async(state, questions, identity=request_identity,
                                             decision_lease=lease)
            assert calls == []
            assert wal.path.read_bytes() == before
            assert lease.inspect().state == 'reserved'
        finally:
            await client.aclose()

    asyncio.run(exercise())


def test_dispatch_reserves_json_nodes_for_failure(tmp_path):
    wal = ProviderDecisionWAL.initialize(tmp_path / 'nodes')
    wal.reserve(identity('a'), REQUEST)
    wal.mark_may_have_been_sent(identity('a'), REQUEST)
    result = {'answers': {'items': [0] * 16_312}, 'usage': {},
              'requested_model': 'model', 'resolved_model': None}
    wal.save_response(identity('a'), REQUEST, result)
    wal.reserve(identity('b'), REQUEST)
    before = wal.path.read_bytes()
    with pytest.raises(WALCapacityError):
        wal.mark_may_have_been_sent(identity('b'), REQUEST)
    assert wal.path.read_bytes() == before


@pytest.mark.parametrize('limit', ['MAX_LEDGER_BYTES', 'MAX_JSON_NODES'])
def test_legacy_dispatches_can_settle_with_less_than_full_reserve(tmp_path, monkeypatch, limit):
    path = tmp_path / 'legacy'
    wal = ProviderDecisionWAL.initialize(path)
    for actor in ('a', 'b', 'c'):
        wal.reserve(identity(actor), REQUEST)
    for actor in ('a', 'b'):
        wal.mark_may_have_been_sent(identity(actor), REQUEST)
    pending = path.read_bytes()

    def settle(actor):
        return ProviderDecisionWAL(path).record_error(
            identity(actor), REQUEST, 'unknown_outcome', module.MAY_HAVE_BEEN_SENT,
        )

    for actor in ('a', 'b'):
        settle(actor)
    settled = path.read_bytes()
    if limit == 'MAX_LEDGER_BYTES':
        boundary = len(settled)
    else:
        def nodes(value):
            children = value.values() if isinstance(value, dict) else (
                value if isinstance(value, list) else ()
            )
            return 1 + sum(nodes(child) for child in children)

        boundary = nodes(module._read_document(path)) - 1  # unsigned ledger
    path.write_bytes(pending)
    monkeypatch.setattr(module, limit, boundary)
    reopened = ProviderDecisionWAL(path)
    with pytest.raises(WALCapacityError):
        reopened.mark_may_have_been_sent(identity('c'), REQUEST)
    with pytest.raises(WALCapacityError):
        reopened.record_error(identity('c'), REQUEST, 'local_admission', module.NOT_SENT)
    assert path.read_bytes() == pending
    for actor in ('a', 'b'):
        assert settle(actor).state == 'ambiguous'
    assert path.read_bytes() == settled


@pytest.mark.parametrize('count', [16_306, 16_317, 16_350])
def test_response_cannot_exhaust_ledger_nodes(tmp_path, count, monkeypatch):
    monkeypatch.setattr(module, 'MAX_RESULT_BYTES', 33_000)
    wal = ProviderDecisionWAL.initialize(tmp_path / 'responses')
    for actor in ('a', 'b'):
        wal.reserve(identity(actor), REQUEST)
        wal.mark_may_have_been_sent(identity(actor), REQUEST)
    before = wal.path.read_bytes()
    # Overflow the projection, unsigned document or individual record.
    result = {'answers': {'items': [0] * count}, 'usage': {},
              'requested_model': 'model', 'resolved_model': None}
    with pytest.raises(WALCapacityError):
        wal.save_response(identity('a'), REQUEST, result)
    assert wal.path.read_bytes() == before
    assert fail(wal, 'b').state == 'failed'


def test_dispatch_checks_projected_cooldown_depth(tmp_path, monkeypatch):
    wal = ProviderDecisionWAL.initialize(tmp_path / 'depth')
    wal.reserve(identity('a'), REQUEST)
    monkeypatch.setattr(module, 'MAX_JSON_DEPTH', 5)
    with pytest.raises(WALCapacityError):
        wal.mark_may_have_been_sent(identity('a'), REQUEST)
    assert wal.inspect(identity('a'), REQUEST).state == 'reserved'


def test_legacy_full_failure_preserves_unchanged_node_deficit(tmp_path, monkeypatch):
    path = tmp_path / 'legacy-full-failure'
    wal = ProviderDecisionWAL.initialize(path)
    for actor in ('a', 'b', 'c'):
        wal.reserve(identity(actor), REQUEST)
    for actor in ('a', 'b'):
        wal.mark_may_have_been_sent(identity(actor), REQUEST)

    document = module._read_document(path)
    del document['ledger_sha256']
    current_nodes = module._check_json_shape(document, max_nodes=None)
    monkeypatch.setattr(module, 'MAX_JSON_NODES', current_nodes + 18)
    assert wal._reservation_deficit(module._read_document(path))[1] == 4
    before = path.read_bytes()
    with pytest.raises(WALCapacityError):
        wal.record_error(identity('c'), REQUEST, 'local_admission', module.NOT_SENT)
    assert path.read_bytes() == before

    reopened = ProviderDecisionWAL(path)
    assert reopened.record_error(identity('a'), REQUEST, 'rate_limit', RESPONSE_RECEIVED,
                                 cooldown=COOLDOWN, http_status=429).state == 'failed'
    assert reopened._reservation_deficit(module._read_document(path))[1] == 4
    assert reopened.record_error(identity('b'), REQUEST, 'unknown_outcome',
                                 module.MAY_HAVE_BEEN_SENT).state == 'ambiguous'
    recovered = ProviderDecisionWAL(path).inspect(identity('a'), REQUEST)
    assert recovered.error_category == 'rate_limit'
    events = module._read_document(path)['records'][0]['events']
    assert events[-1]['cooldown'] == COOLDOWN
    assert events[-1]['http_status'] == 429
