from types import SimpleNamespace

import pytest

from jev_factorio.backends.mock import MockBackend
from jev_factorio.operational_safety import (
    MaintenanceAdmissionClosed,
    RuntimeSafety,
    SafetyStateError,
    atomic_json,
    request_maintenance,
    safety_dir,
    verify_quiescence,
)


@pytest.fixture
def campaign(tmp_path):
    checkpoint = tmp_path / "checkpoint.json"
    snapshot = MockBackend().observe()
    memory = SimpleNamespace(
        session_id=snapshot.session_id, pending=None, completed_goals=[], attempt_outcomes=[],
    )
    atomic_json(checkpoint, {"session_id": memory.session_id})
    time = SimpleNamespace(now=0.0)

    def clock():
        return time.now

    runtime = RuntimeSafety(checkpoint, clock=clock)

    def publish():
        return runtime.publish(memory, snapshot, process_id="test-controller", provenance={})

    return SimpleNamespace(
        checkpoint=checkpoint, memory=memory, snapshot=snapshot, time=time, clock=clock,
        runtime=runtime, publish=publish,
    )


def test_fresh_acknowledgement_expires_and_dispatch_stays_closed(campaign):
    request = request_maintenance(campaign.checkpoint, timeout=2, clock=campaign.clock)
    campaign.time.now = request["deadline"] - 0.125
    acknowledgement = campaign.publish()
    assert acknowledgement["phase"] == "quiescent"
    assert verify_quiescence(
        campaign.checkpoint, request["request_id"], clock=campaign.clock,
    ) == acknowledgement

    directory = safety_dir(campaign.checkpoint)
    marker = directory / "maintenance.json"
    evidence = {
        path: path.read_bytes()
        for path in (campaign.checkpoint, marker, directory / "health.json")
    }
    campaign.time.now = request["deadline"] + 0.125
    with pytest.raises(SafetyStateError):
        verify_quiescence(campaign.checkpoint, request["request_id"], clock=campaign.clock)
    assert campaign.runtime.admission(campaign.memory, campaign.snapshot) == "quiescence_timeout"
    with pytest.raises(MaintenanceAdmissionClosed):
        campaign.runtime.before_dispatch(campaign.memory.session_id)
    for path, original_value in evidence.items():
        assert path.read_bytes() == original_value
    assert campaign.publish()["phase"] == "quiescence_timeout"
    assert marker.read_bytes() == evidence[marker]


@pytest.mark.parametrize(
    ("published_at", "verified_at"),
    [(0.875, 1.125), (1.5, 1.25)],
    ids=["acknowledgement-before-request", "verification-clock-rollback"],
)
def test_quiescence_rejects_timestamps_outside_request_order(campaign, published_at, verified_at):
    campaign.time.now = 1.0
    request = request_maintenance(campaign.checkpoint, timeout=2, clock=campaign.clock)
    campaign.time.now = published_at
    campaign.publish()
    campaign.time.now = verified_at
    with pytest.raises(SafetyStateError):
        verify_quiescence(campaign.checkpoint, request["request_id"], clock=campaign.clock)


@pytest.mark.parametrize(
    ("published_at", "verified_at"),
    [(0.0, 0.25), (0.25, 0.375), (0.5, 0.5)],
    ids=["at-request-start", "inside-short-window", "at-exact-deadline"],
)
def test_quiescence_accepts_acknowledgements_in_short_window(campaign, published_at, verified_at):
    request = request_maintenance(campaign.checkpoint, timeout=0.5, clock=campaign.clock)
    campaign.time.now = published_at
    acknowledgement = campaign.publish()
    assert acknowledgement["phase"] == "quiescent"
    campaign.time.now = verified_at
    assert verify_quiescence(
        campaign.checkpoint, request["request_id"], clock=campaign.clock,
    ) == acknowledgement


def test_quiescence_keeps_independent_maximum_age(campaign):
    request = request_maintenance(campaign.checkpoint, timeout=30, clock=campaign.clock)
    campaign.time.now = 1.0
    acknowledgement = campaign.publish()
    campaign.time.now = 16.0
    assert verify_quiescence(
        campaign.checkpoint, request["request_id"], clock=campaign.clock,
    ) == acknowledgement
    campaign.time.now = 16.125
    with pytest.raises(SafetyStateError):
        verify_quiescence(campaign.checkpoint, request["request_id"], clock=campaign.clock)


@pytest.mark.parametrize("field", ["requested_at", "deadline", "at"])
@pytest.mark.parametrize("value", [True, 10**400], ids=["boolean", "overflowing-integer"])
def test_quiescence_rejects_invalid_persisted_timestamps(campaign, field, value):
    request = request_maintenance(campaign.checkpoint, timeout=2, clock=campaign.clock)
    campaign.time.now = 0.5
    acknowledgement = campaign.publish()
    directory = safety_dir(campaign.checkpoint)
    if field == "at":
        atomic_json(directory / "health.json", {**acknowledgement, field: value})
    else:
        atomic_json(directory / "maintenance.json", {**request, field: value})
    campaign.time.now = 1.0
    with pytest.raises(SafetyStateError):
        verify_quiescence(campaign.checkpoint, request["request_id"], clock=campaign.clock)


@pytest.fixture(
    params=[True, 10**400, float("inf"), float("nan")],
    ids=["boolean", "overflowing-integer", "infinity", "nan"],
)
def invalid_timestamp(request):
    return request.param


def test_quiescence_rejects_invalid_verification_clock(campaign, invalid_timestamp):
    request = request_maintenance(campaign.checkpoint, timeout=2, clock=campaign.clock)
    campaign.time.now = 0.5
    campaign.publish()
    campaign.time.now = invalid_timestamp
    with pytest.raises(SafetyStateError):
        verify_quiescence(campaign.checkpoint, request["request_id"], clock=campaign.clock)


def test_request_rejects_invalid_clock_without_installing_marker(campaign, invalid_timestamp):
    campaign.time.now = invalid_timestamp
    with pytest.raises(SafetyStateError):
        request_maintenance(campaign.checkpoint, timeout=2.0, clock=campaign.clock)
    assert not (safety_dir(campaign.checkpoint) / "maintenance.json").exists()


def test_publication_rejects_invalid_clock_without_replacing_health(campaign, invalid_timestamp):
    request_maintenance(campaign.checkpoint, timeout=2, clock=campaign.clock)
    campaign.time.now = 0.5
    campaign.publish()
    health = safety_dir(campaign.checkpoint) / "health.json"
    previous_health = health.read_bytes()

    campaign.time.now = invalid_timestamp
    with pytest.raises(SafetyStateError):
        campaign.publish()
    assert health.read_bytes() == previous_health
