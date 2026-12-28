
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
