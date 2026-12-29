"""Offline diagnostics must use the reconstructed final wait observation."""
import json
import subprocess
import sys
from copy import deepcopy

import pytest

from attempt_helpers import ReceiptBackend, controller, install_plan
from jev_factorio.wait_record_codec import Encoder, MARKER, encode_line, persistent_wait
from test_wait_record_codec import gameplay


def captures(monkeypatch, tmp_path, final_has_receipt):
    backend = ReceiptBackend("delayed")
    install_plan(monkeypatch, backend)
    loop = controller(tmp_path, backend)
    loop.step()
    checkpoint = tmp_path / "checkpoint.json"
    missing = deepcopy(backend.state.for_jev())
    backend.publish()
    matching = deepcopy(backend.state.for_jev())
    anchor_state, final_state = (missing, matching) if final_has_receipt else (matching, missing)
    anchor_state["tick"] = 20
    final_state["tick"] = 30

    anchor = gameplay(20, session="receipt-session")
    anchor.update(world_kind="mock", target="bootstrap_mining", state=deepcopy(anchor_state),
                  after_state=deepcopy(anchor_state))
    anchor["observation_context"] = {"facts": ["unchanged factory evidence"] * 300}
    final = deepcopy(anchor)
    final.update(tick=30, after_state=deepcopy(final_state))
    assert persistent_wait(final, "gameplay")
    full = tmp_path / "full.jsonl"
    full.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in (anchor, final)))
    compact = tmp_path / "compact.jsonl"
    encoder = Encoder("gameplay")
    with compact.open("wb") as stream:
        for row in (anchor, final):
            prepared = encoder.prepare(row, wait=persistent_wait(row, "gameplay"))
            line = encode_line(prepared)
            stream.write(line)
            encoder.commit(prepared, len(line))
    physical = [json.loads(line) for line in compact.read_bytes().splitlines()]
    assert MARKER not in physical[0] and MARKER in physical[-1]
    return checkpoint, full, compact, physical


def run_cli(checkpoint, log):
    return subprocess.run(
        [sys.executable, "-m", "jev_factorio.diagnostics", str(checkpoint),
         "--session-id", "receipt-session", "--target", "bootstrap_mining", "--log", str(log)],
        capture_output=True, text=True, timeout=10,
    )


@pytest.mark.parametrize("final_has_receipt,assessment", [
    (False, "missing_receipt_unresolved"),
    (True, "full_matching_receipt_in_capture"),
])
def test_compact_tail_reports_latest_observation(monkeypatch, tmp_path, final_has_receipt, assessment):
    checkpoint, full, compact, _ = captures(monkeypatch, tmp_path, final_has_receipt)
    paths = (checkpoint, full, compact)
    before = {path: path.read_bytes() for path in paths}
    reports = []
    for log in (full, compact):
        result = run_cli(checkpoint, log)
        assert result.returncode == 0, result.stderr
        reports.append(json.loads(result.stdout))
        assert all(path.read_bytes() == before[path] for path in paths)
    assert reports[0] == reports[1]
    assert reports[0]["observation_tick"] == 30
    assert reports[0]["assessment"] == assessment
    assert reports[0]["read_only"] is True
    assert reports[0]["replay_authorized"] is False


@pytest.mark.parametrize("damage", ["damaged_reference", "missing_anchor"])
def test_compact_tail_reconstruction_failure_is_controlled(monkeypatch, tmp_path, damage):
    checkpoint, full, compact, physical = captures(monkeypatch, tmp_path, True)
    if damage == "missing_anchor":
        physical.pop(0)
    else:
        physical[-1][MARKER]["anchor_sha256"] = "0" * 64
    compact.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in physical))
    paths = (checkpoint, full, compact)
    before = {path: path.read_bytes() for path in paths}
    result = run_cli(checkpoint, compact)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "Invalid or incompatible captured evidence" in result.stderr
    assert "no files or game state were changed" in result.stderr
    assert "Traceback" not in result.stderr
    assert all(path.read_bytes() == before[path] for path in paths)
