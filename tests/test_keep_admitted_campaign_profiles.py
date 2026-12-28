"""Campaign profiles belong to the admitted controller iteration."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from jev_factorio.backends.mock import MockBackend
from jev_factorio.campaign_controller import campaign_loop_type
from jev_factorio.controller import AsyncControllerBusy, HierarchicalLoop
from jev_factorio.jev_client import AsyncMockJevClient


class GatedProfileBackend(MockBackend):
    def __init__(self):
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()
        self.observations = 0
        self.actions = 0
        self.fail_next_observation = False

    def observe(self):
        self.observations += 1
        if self.fail_next_observation:
            self.fail_next_observation = False
            raise RuntimeError("injected observation failure")
        snapshot = super().observe()
        self.last_observation_profile = {"observation": self.observations}
        return snapshot

    def act(self, action):
        self.actions += 1
        if self.actions == 1:
            self.entered.set()
            if not self.release.wait(60):
                raise TimeoutError("action was not released")
        return super().act(action)


def make_loop(tmp_path, backend, async_mode):
    kwargs = {"policy": "deterministic"}
    if async_mode:
        kwargs = {"policy": "jev", "jev": AsyncMockJevClient(), "async_decisions": True}
    loop = campaign_loop_type(HierarchicalLoop)(
        backend, target="bootstrap_mining", checkpoint=str(tmp_path / "campaign.json"),
        tick_seconds=0, **kwargs)
    loop.provenance["code_revision"] = {"commit": "a" * 40, "source_sha256": "b" * 64}
    return loop


@pytest.mark.parametrize("async_mode", [False, True], ids=["sync", "async-worker"])
def test_rejected_overlap_preserves_admitted_profiles_and_next_step(tmp_path, async_mode):
    backend = GatedProfileBackend()
    loop = make_loop(tmp_path, backend, async_mode)

    def admitted():
        return asyncio.run(loop.step_async()) if async_mode else loop.step()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(admitted)
        try:
            assert backend.entered.wait(30)
            assert loop._campaign_profiles == [{"observation": 1}, {"observation": 2}]
            error = RuntimeError if async_mode else AsyncControllerBusy
            with pytest.raises(error, match="stepped with await step_async|already has a controller step"):
                loop.step()
            assert loop._campaign_profiles == [{"observation": 1}, {"observation": 2}]
            assert backend.actions == 1
        finally:
            backend.release.set()
        record = future.result(timeout=60)
    assert record["verified"] is True
    assert record["observation_profiles"] == [{"observation": 1}, {"observation": 2}, {"observation": 3}]
    assert backend.actions == 1
    # Async controllers bind to their first event loop, so exercise the next
    # iteration within a single loop in the dedicated async test below.
    if not async_mode:
        next_record = loop.step()
        assert next_record["observation_profiles"] == [
            {"observation": 4}, {"observation": 5}, {"observation": 6}]


def test_async_worker_next_iteration_starts_clean(tmp_path):
    backend = GatedProfileBackend()
    backend.release.set()
    loop = make_loop(tmp_path, backend, True)

    async def run():
        return await loop.step_async(), await loop.step_async()

    first, second = asyncio.run(run())
    assert first["observation_profiles"] == [{"observation": i} for i in (1, 2, 3)]
    assert second["observation_profiles"] == [{"observation": i} for i in (4, 5, 6)]


def test_observation_failure_resets_profiles_on_recovery(tmp_path):
    backend = GatedProfileBackend()
    backend.release.set()
    loop = make_loop(tmp_path, backend, False)
    loop.step()
    backend.fail_next_observation = True
    with pytest.raises(RuntimeError, match="injected observation failure"):
        loop.step()
    assert loop._campaign_profiles == []
    record = loop.step()
    assert record["observation_profiles"] == [{"observation": i} for i in (5, 6, 7)]


def test_profile_history_keeps_latest_four(tmp_path):
    backend = GatedProfileBackend()
    loop = make_loop(tmp_path, backend, False)
    loop._observe()
    for _ in range(5):
        loop._observe("pre_dispatch_observe")
    assert loop._campaign_profiles == [{"observation": i} for i in (3, 4, 5, 6)]


def test_two_stage_selection_keeps_latest_four_observations(tmp_path, monkeypatch):
    import test_two_stage_controller as two_stage
    from test_blocked_persistence import LiveMockBackend

    class ProfiledBackend(LiveMockBackend):
        def observe(self):
            snapshot = super().observe()
            self.last_observation_profile = {"observation": self.observations}
            return snapshot

    monkeypatch.setattr(two_stage, "HierarchicalLoop", campaign_loop_type(HierarchicalLoop))
    backend = ProfiledBackend()
    client = two_stage.LiveClient()
    loop, _, _ = two_stage.campaign(tmp_path, monkeypatch, client=client, backend=backend)
    record = loop.step()
    assert len(client.calls) == 2
    assert backend.actions == ["walk_to_coal"]
    assert backend.observations == 7
    assert record["observation_profiles"] == [{"observation": i} for i in (4, 5, 6, 7)]
