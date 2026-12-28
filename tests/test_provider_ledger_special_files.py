from __future__ import annotations

import os
import stat
import subprocess
import sys

import pytest

from jev_factorio.provider_decision_wal import (
    ProviderDecisionIdentity,
    ProviderDecisionWAL,
    WALResponseConsumed,
)


IDENTITY = ProviderDecisionIdentity(
    "session", "actor", "observation", "decision", "mock", "model", "request",
)
REQUEST = {"candidate_ids": ["plan"]}
RESULT = {
    "answers": {"plan": {"rank": 1}},
    "usage": {"input_tokens": 1, "output_tokens": 1},
    "requested_model": "model",
    "resolved_model": "model",
}


@pytest.mark.skipif(
    not hasattr(os, "mkfifo") or not hasattr(os, "O_NONBLOCK"),
    reason="FIFO and nonblocking open are required",
)
@pytest.mark.parametrize("operation", ["inspect", "mark_may_have_been_sent"])
def test_fifo_is_rejected_promptly_without_transport_or_replacement(tmp_path, operation):
    path = tmp_path / "ledger"
    os.mkfifo(path, 0o600)
    original = path.stat()
    marker = tmp_path / "transport-entered"
    script = '''
import sys
from pathlib import Path
from jev_factorio.provider_decision_wal import ProviderDecisionIdentity, ProviderDecisionWAL, WALIntegrityError
path, operation, marker = sys.argv[1:]
identity = ProviderDecisionIdentity("session", "actor", "observation", "decision", "mock", "model", "request")
try:
    getattr(ProviderDecisionWAL(Path(path)), operation)(identity, {"candidate_ids": ["plan"]})
except WALIntegrityError:
    pass
else:
    Path(marker).write_text("entered")
    raise AssertionError("invalid ledger accepted")
'''
    subprocess.run(
        [sys.executable, "-c", script, str(path), operation, str(marker)],
        check=True, timeout=5, capture_output=True, text=True,
    )
    current = path.stat()
    assert stat.S_ISFIFO(current.st_mode)
    assert (current.st_dev, current.st_ino, current.st_mode) == (
        original.st_dev, original.st_ino, original.st_mode,
    )
    assert not marker.exists()


def test_private_regular_ledger_recovers_until_consumed(tmp_path):
    path = tmp_path / "ledger"
    wal = ProviderDecisionWAL.initialize(path)
    wal.reserve(IDENTITY, REQUEST)
    wal.mark_may_have_been_sent(IDENTITY, REQUEST)
    saved = wal.save_response(IDENTITY, REQUEST, RESULT)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0
    reopened = ProviderDecisionWAL(path)
    recovered = reopened.recover_response(IDENTITY, REQUEST)
    assert recovered == saved
    assert recovered.result["answers"]["plan"]["rank"] == 1
    consumed = reopened.consume_response(IDENTITY, REQUEST, recovered.result_sha256)
    assert consumed.state == "consumed"
    with pytest.raises(WALResponseConsumed):
        ProviderDecisionWAL(path).recover_response(IDENTITY, REQUEST)
