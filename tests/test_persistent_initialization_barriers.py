"""The one-use intent is durable before native backend construction."""
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from jev_factorio import main, new_campaign
from test_fresh_persistent_campaign import CONTEXT, invocation


def same_file(descriptor, path):
    stat = os.fstat(descriptor)
    expected = path.stat()
    return (stat.st_dev, stat.st_ino) == (expected.st_dev, expected.st_ino)


@pytest.mark.parametrize("boundary", [
    "file",
    pytest.param("directory", marks=pytest.mark.skipif(os.name != "posix", reason="POSIX directory fsync")),
])
def test_failed_intent_sync_prevents_backend_and_retry(invocation, monkeypatch, tmp_path, capsys, boundary):
    checkpoint = tmp_path / "controller.json"
    intent = new_campaign.intent_path(checkpoint)
    real_fsync = os.fsync
    failures = []

    def fail_intent_sync(descriptor):
        target = intent if boundary == "file" else tmp_path
        if target.exists() and same_file(descriptor, target):
            failures.append(boundary)
            raise OSError("injected intent sync failure")
        return real_fsync(descriptor)

    monkeypatch.setattr(new_campaign.os, "fsync", fail_intent_sync)
    monkeypatch.setattr(main, "make_backend", lambda *a, **kw: pytest.fail("backend started"))
    with pytest.raises(SystemExit) as error:
        main.cli()
    assert error.value.code == 2
    assert "New campaign admission failed; backend not started" in capsys.readouterr().err
    assert failures == [boundary]
    assert not checkpoint.exists()
    original = intent.read_bytes()
    value = json.loads(original)
    assert value["provenance"] == CONTEXT
    assert value["automatic_initialization_retry_allowed"] is False

    invocation[invocation.index("--run-dir") + 1] = str(tmp_path / "other-research")
    with pytest.raises(SystemExit) as error:
        main.cli()
    assert error.value.code == 2
    assert "initialization intent already exists" in capsys.readouterr().err
    assert not checkpoint.exists()
    assert intent.read_bytes() == original
    assert failures == [boundary]


def test_successful_reservation_syncs_file_then_directory(monkeypatch, tmp_path):
    checkpoint = tmp_path / "controller.json"
    intent = new_campaign.intent_path(checkpoint)
    real_fsync = os.fsync
    events = []

    def observe_sync(descriptor):
        if intent.exists() and same_file(descriptor, intent):
            assert json.loads(intent.read_bytes())["provenance"] == CONTEXT
            events.append("file")
        elif same_file(descriptor, tmp_path):
            events.append("directory")
        else:
            pytest.fail("unexpected synchronization target")
        return real_fsync(descriptor)

    monkeypatch.setattr(new_campaign.os, "fsync", observe_sync)
    new_campaign.reserve(checkpoint, CONTEXT)
    assert events == (["file", "directory"] if os.name == "posix" else ["file"])
    assert json.loads(intent.read_bytes()) == {
        "schema": 1, "phase": "initialization_requested", "provenance": CONTEXT,
        "automatic_initialization_retry_allowed": False,
    }
    assert not checkpoint.exists()


def test_racing_reservations_preserve_winner(monkeypatch, tmp_path):
    checkpoint = tmp_path / "controller.json"
    intent = new_campaign.intent_path(checkpoint)
    barrier = threading.Barrier(2)
    real_open = os.open
    contexts = [{"contender": "first"}, {"contender": "second"}]

    def synchronized_open(path, flags, *args, **kwargs):
        if path == intent and flags & os.O_EXCL:
            barrier.wait(timeout=10)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(new_campaign.os, "open", synchronized_open)

    def attempt(context):
        try:
            new_campaign.reserve(checkpoint, context)
        except FileExistsError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(attempt, contexts))
    assert sorted(outcomes) == [False, True]
    original = intent.read_bytes()
    assert json.loads(original) == {
        "schema": 1, "phase": "initialization_requested",
        "provenance": contexts[outcomes.index(True)],
        "automatic_initialization_retry_allowed": False,
    }
    assert not checkpoint.exists()
    with pytest.raises(ValueError, match="initialization intent already exists"):
        new_campaign.reserve(checkpoint, {"contender": "later"})
    assert intent.read_bytes() == original
