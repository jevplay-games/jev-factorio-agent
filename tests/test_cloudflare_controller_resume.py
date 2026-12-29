"""Offline Cloudflare wire and durable controller replay controls."""
import asyncio
import base64
import hashlib
import json

import httpx
import pytest

from jev_factorio.backends.mock import MockBackend
from jev_factorio.controller import HierarchicalLoop
from jev_factorio.jev_client import AsyncCloudflareJevClient, MockJevClient
from jev_factorio.provider_health import SafetyStateError


SOURCE = {"commit": "a" * 40, "source_sha256": "b" * 64}
MODEL = "offline-model"
TOKEN = "dummy-token-never-persist"
USAGE = {"input_tokens": 17, "output_tokens": 3}
RESOLVED = "offline-resolved-model"


class Interrupted(RuntimeError):
    pass


def controller(tmp_path, backend, client, *, resume=False):
    loop = HierarchicalLoop(
        backend, jev=client, policy="jev", target="bootstrap_mining",
        checkpoint=str(tmp_path / "campaign.json"), resume_controller=resume,
        tick_seconds=0, async_decisions=True,
    )
    loop.provenance["code_revision"] = SOURCE
    return loop


@pytest.mark.parametrize("changed_identity", [False, True])
def test_cloudflare_saved_response_resume(tmp_path, changed_identity):
    requests = []
    backend = MockBackend()

    def handler(request):
        requests.append(request.content)
        payload = json.loads(request.content)
        assert set(payload) == {"model", "input"}
        assert payload["model"] == MODEL
        assert set(payload["input"]) == {"state", "questions"}
        answers = MockJevClient().evaluate(**payload["input"])
        return httpx.Response(200, json={"success": True, "result": {
            "answers": answers, "usage": USAGE, "model": RESOLVED,
        }})

    def client(account="offline-account"):
        return AsyncCloudflareJevClient(
            account, TOKEN, model=MODEL, transport=httpx.MockTransport(handler),
        )

    async def exercise():
        first_client = client()
        first = controller(tmp_path, backend, first_client)

        def interrupt():
            raise Interrupted("after durable response, before selection")

        first._trace_decision = interrupt
        try:
            with pytest.raises(Interrupted):
                await first.step_async()
            record = first._async_archive.load(first.memory.async_decision)
            lease = first._async_lease_from_record(record)
            saved = lease.inspect()
            assert saved.state == "response_received"
            assert saved.result["usage"] == USAGE
            assert saved.result["requested_model"] == MODEL
            assert saved.result["resolved_model"] == RESOLVED
            assert first.memory.active_plan is None
            assert backend.tick == 0
        finally:
            await first.aclose_async_provider()

        archived_body = base64.b64decode(
            record["provider"]["wire_body_base64"], validate=True,
        )
        assert requests == [archived_body]
        assert hashlib.sha256(archived_body).hexdigest() == record["provider"]["wire_body_sha256"]
        payload = json.loads(archived_body)
        assert payload["input"]["state"] == record["selector"]["state"]
        assert payload["input"]["questions"] == record["selector"]["questions"]

        second_client = client("different-account" if changed_identity else "offline-account")
        try:
            if changed_identity:
                before = {path: path.read_bytes() for path in tmp_path.rglob("*")
                          if path.is_file()}
                with pytest.raises(SafetyStateError, match="identity or schema differs"):
                    controller(tmp_path, backend, second_client, resume=True)
                assert {path: path.read_bytes() for path in before} == before
                assert backend.tick == 0
                assert lease.inspect().state == "response_received"
            else:
                second = controller(tmp_path, backend, second_client, resume=True)
                result = await second.step_async()
                assert result["action"] == "walk_to_coal"
                assert result["verified"] is True
                assert backend.tick == 1
                assert second.memory.attempt_outcomes[-1]["outcome"] == "verified"
                assert second.memory.async_decision is None
                assert second._async_lease_from_record(record).inspect().state == "consumed"
        finally:
            await second_client.aclose()
        assert len(requests) == 1
        for path in tmp_path.rglob("*"):
            if path.is_file():
                assert TOKEN.encode() not in path.read_bytes()

    asyncio.run(exercise())
