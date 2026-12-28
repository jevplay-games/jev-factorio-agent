"""The last paid component remains owned across a controller checkpoint failure."""
from copy import deepcopy
import json

import pytest

from jev_factorio import solid_routes as routes
from solid_routes_fixtures import ROUTE, row
from test_solid_route_integration import Backend, Loop, controller


def interrupted_final_placement(tmp_path):
    backend = Backend()
    loop = controller(backend, tmp_path)
    for _ in range(3):
        assert loop.step()["verified"]
    prefix = deepcopy(loop.memory.solid_commitments[ROUTE]["parts"])
    assert list(prefix) == ["receive", "belt:2", "belt:1"]
    assert not row(backend.state)["topology"]
    before_inventory = deepcopy(backend.state.inventory)
    primary = OSError("final receipt checkpoint failure")

    def fail_save():
        loop.memory.save = lambda path: (_ for _ in ()).throw(primary)

    backend.post_dispatch = fail_save
    with pytest.raises(OSError, match="final receipt checkpoint failure") as caught:
        loop.step()
    assert caught.value is primary
    backend.post_dispatch = lambda: None
    assert len(backend.calls) == 4
    final = backend.calls[-1][1]
    assert final["part"] == "send"
    saved = json.loads(backend.checkpoint.read_text())
    assert saved["pending"]["dispatch"] == "prepared"
    assert saved["active_plan"]["steps"][0]["parameters"] == final
    assert saved["solid_commitments"][ROUTE]["parts"] == prefix
    assert row(backend.state)["topology"]
    assert row(backend.state)["parts"]["send"]["receipt"] == final["receipt"]
    assert backend.state.inventory["inserter"] == before_inventory["inserter"] - 1
    assert backend.state.inventory["transport-belt"] == before_inventory["transport-belt"]
    return backend, prefix, final


def test_final_paid_receipt_reconciles_and_survives_second_restart(tmp_path):
    backend, prefix, final = interrupted_final_placement(tmp_path)
    paid = deepcopy(row(backend.state)["parts"])
    inventory = deepcopy(backend.state.inventory)
    assert not routes.flow_complete(ROUTE, final["layout"], backend.state)

    resumed = controller(backend, tmp_path, resume=True)
    assert resumed.step()["verified"]
    assert resumed.memory.pending is None
    assert resumed.memory.solid_commitments[ROUTE]["parts"] == paid
    assert {key: paid[key] for key in prefix} == prefix
    assert paid["send"]["receipt"] == final["receipt"]
    assert len(backend.calls) == 4 and backend.state.inventory == inventory

    saved = Loop.memory_type.load(backend.checkpoint, backend.state.session_id, "rocket_launch")
    assert saved.solid_commitments[ROUTE]["parts"] == paid
    assert saved.pending is None

    again = controller(backend, tmp_path, resume=True)
    again.step()
    assert again.memory.solid_commitments[ROUTE]["parts"] == paid
    assert again.memory.pending is None
    assert len(backend.calls) == 4 and backend.state.inventory == inventory
    assert not routes.flow_complete(ROUTE, final["layout"], backend.state)


def test_mismatched_final_receipt_retains_ownership_without_replacement(tmp_path):
    backend, prefix, final = interrupted_final_placement(tmp_path)
    row(backend.state)["parts"]["send"]["receipt"] = "different-final-receipt"
    inventory = deepcopy(backend.state.inventory)
    resumed = controller(backend, tmp_path, resume=True)
    record = resumed.step()
    assert not record["verified"]
    assert resumed.memory.pending is not None
    assert resumed.memory.active_plan["steps"][0]["parameters"] == final
    owned = resumed.memory.solid_commitments[ROUTE]["parts"]
    assert {key: owned[key] for key in prefix} == prefix
    assert owned["send"] == row(backend.state)["parts"]["send"]
    assert owned["send"]["receipt"] != final["receipt"]
    assert len(backend.calls) == 4 and backend.state.inventory == inventory
    again = controller(backend, tmp_path, resume=True)
    again.step()
    assert again.memory.pending is not None
    assert again.memory.solid_commitments[ROUTE]["parts"] == owned
    assert len(backend.calls) == 4 and backend.state.inventory == inventory


@pytest.mark.parametrize("receipt", ["unrelated-receipt", "receipt:other-part"])
def test_final_receipt_mismatch_is_saved_as_uncertain_evidence(tmp_path, receipt):
    backend, prefix, final = interrupted_final_placement(tmp_path)
    row(backend.state)["parts"]["send"]["receipt"] = receipt
    resumed = controller(backend, tmp_path, resume=True)
    result = resumed.step()
    assert not result["verified"]
    assert resumed.memory.status == "uncertain"
    assert resumed.memory.pending is not None
    saved = Loop.memory_type.load(backend.checkpoint, backend.state.session_id, "rocket_launch")
    assert {key: saved.solid_commitments[ROUTE]["parts"][key] for key in prefix} == prefix
    assert saved.solid_commitments[ROUTE]["parts"]["send"]["receipt"] == receipt
    assert saved.active_plan["steps"][0]["parameters"] == final
    assert len(backend.calls) == 4
