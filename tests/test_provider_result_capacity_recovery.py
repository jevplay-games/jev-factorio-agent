"""A response that cannot fit must not become a replayable decision."""

import pytest

from jev_factorio import provider_decision_wal as ledger_module
from jev_factorio.provider_decision_wal import (
    MAY_HAVE_BEEN_SENT, NOT_SENT, ProviderDecisionIdentity, ProviderDecisionWAL,
    WALAmbiguousRequest, WALCapacityError, WALInvalidTransition, WALResponseConsumed,
)


def identity(label):
    return ProviderDecisionIdentity("session", "actor", f"observation-{label}",
                                    f"decision-{label}", "mock", "model", f"request-{label}")


def result(answer):
    return {"answers": {"choice": answer}, "usage": None,
            "requested_model": "model", "resolved_model": None}


def dispatch_or_recover(wal, item, request, transport):
    record = wal.reserve(item, request)
    if record.state != "reserved":
        return wal.recover_response(item, request)
    wal.mark_may_have_been_sent(item, request)
    return wal.save_response(item, request, transport(request))


def test_dispatched_result_exceeding_remaining_space_is_ambiguous(tmp_path, monkeypatch):
    path = tmp_path / "ledger.json"
    wal = ProviderDecisionWAL.initialize(path)
    prior, item = identity("prior"), identity("large")
    prior_request, request = {"query": "prior"}, {"query": "large"}
    wal.reserve(prior, prior_request)
    wal.record_error(prior, prior_request, "local_admission", NOT_SENT)
    prior_record = wal.inspect(prior, prior_request)
    calls = []
    large_result = result("é" * 1500)

    # The result is valid and storable when the ledger has its normal limit.
    control = ProviderDecisionWAL.initialize(tmp_path / "unlimited.json")
    control.reserve(item, request)
    control.mark_may_have_been_sent(item, request)
    assert control.save_response(item, request, large_result).state == "response_received"

    monkeypatch.setattr(ledger_module, "MAX_LEDGER_BYTES", 7000)

    def transport(payload):
        calls.append(payload)
        return large_result

    with pytest.raises(WALCapacityError, match="ledger byte bound"):
        dispatch_or_recover(wal, item, request, transport)
    assert calls == [request]
    sent_bytes = path.read_bytes()
    sent = wal.inspect(item, request)
    assert sent.state == "may_have_been_sent"
    assert sent.phase == MAY_HAVE_BEEN_SENT
    assert sent.result is None and sent.result_sha256 is None
    with pytest.raises(WALInvalidTransition):
        wal.consume_response(item, request, "0" * 64)
    assert path.read_bytes() == sent_bytes

    # The same admitted history has room for a small terminal event.
    terminal_path = tmp_path / "terminal.json"
    terminal_path.write_bytes(sent_bytes)
    terminal_path.chmod(0o600)
    terminal = ProviderDecisionWAL(terminal_path)
    assert terminal.record_error(item, request, "unknown_outcome", MAY_HAVE_BEEN_SENT).state == "ambiguous"
    assert terminal.inspect(prior, prior_request) == prior_record

    reopened = ProviderDecisionWAL(path)
    with pytest.raises(WALAmbiguousRequest):
        dispatch_or_recover(reopened, item, request, transport)
    assert len(calls) == 1
    assert reopened.inspect(item, request) == sent
    assert reopened.inspect(prior, prior_request) == prior_record
    assert path.read_bytes() == sent_bytes


def test_small_result_survives_restart_and_consumption(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger_module, "MAX_LEDGER_BYTES", 7000)
    path = tmp_path / "ledger.json"
    wal = ProviderDecisionWAL.initialize(path)
    item, request = identity("small"), {"query": "small"}
    calls = []

    def transport(payload):
        calls.append(payload)
        return result("yes")

    saved = dispatch_or_recover(wal, item, request, transport)
    reopened = ProviderDecisionWAL(path)
    recovered = dispatch_or_recover(reopened, item, request, transport)
    assert recovered == saved
    assert recovered.result["answers"]["choice"] == "yes"
    assert calls == [request]
    assert reopened.consume_response(item, request, recovered.result_sha256).state == "consumed"
    again = ProviderDecisionWAL(path)
    assert again.inspect(item, request).state == "consumed"
    with pytest.raises(WALResponseConsumed):
        dispatch_or_recover(again, item, request, transport)
    assert calls == [request]
