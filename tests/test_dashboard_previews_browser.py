"""Render every dashboard layout and evidence state with synthetic data.

Each case checks that the page fits its viewport without script errors. Set
DASHBOARD_PREVIEW_DIR to also save the PNGs, which CI publishes for reviewers.
"""
import json
import os
import time
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api", reason="Install .[dashboard-test] for browser tests")
from test_dashboard_browser import live, seed  # noqa: F401 (fixture)
from test_dashboard_mission import mission_state

LAYOUTS = {"default": ("/", 1440, 1000), "studio": ("/?studio=1", 1920, 1080),
           "overlay": ("/?overlay=1", 1920, 1080), "tablet": ("/", 760, 1024), "phone": ("/", 390, 844)}

LEGACY = """() => {
    events.close();
    const snapshot = JSON.parse(JSON.stringify(latest));
    snapshot.source.mode = "legacy";
    Object.assign(snapshot.view, {request: null, plan: null, action: "observe", verified: false,
      outcome: "Waiting for the in-flight postcondition",
      pending: {started_tick: 1986778, polls: 3, action: "factory_insert", dispatch: "returned"}});
    snapshot.view.state = {...snapshot.view.state, tick: 1988600, player_position: [34.4, 63.8],
      inventory: {"iron-plate": 55, "coal": 40, "copper-plate": 1200, "logistic-science-pack": 11},
      researched: ["automation", "logistics", "logistic-science-pack", "steel-processing"],
      drill_status: "waiting_for_space_in_destination", drill_fuel: 5, drill_output_connected: false};
    snapshot.events = [
      {action: "factory_craft_job", tick: 1986100, verified: true, outcome: "Placed lab for utility:lab"},
      {action: "factory_insert", tick: 1986400, verified: true, outcome: "Transferred 5 coal (1:factory_insert:input:147:drill:coal)"},
      {action: "observe", tick: 1986600, verified: false, outcome: "Waiting for native production or research"},
      {action: "factory_insert", tick: 1986778, verified: false, outcome: "Waiting for the in-flight postcondition"}];
    latest = snapshot; receivedAt = performance.now(); render(snapshot); refreshStatus();
}"""
STALE = """() => {
    events.close();
    latest = JSON.parse(JSON.stringify(latest));
    latest.server_time += 600; receivedAt = performance.now(); refreshStatus();
}"""


def populate(page, writer):
    from jev_factorio import research_catalog
    from jev_factorio.dashboard import project_state
    from test_research_catalog import DATA_20, raw_catalog
    writer.path.with_name("supervisor.json").write_text(json.dumps({
        "session_id": "mock:browser-test", "phase": "gameplay", "started_at": time.time() - 7384,
        "cutoff": time.time() + 7200, "repair_required": False, "attempt": 0}))
    research_catalog.write(writer.path.with_name(research_catalog.FILENAME), raw_catalog(DATA_20))
    plan = seed(writer)
    raw = mission_state()
    raw["session_id"] = raw["factory"]["launch_readiness"]["session_id"] = "mock:browser-test"
    raw["factory"].update(research="logistic-science-pack", research_progress=0.42)
    raw.update(world_kind="mock", player_position=[12, 0], drill_status="working", drill_fuel=5,
               drill_output_connected=True, iron_ore_collected=8,
               inventory={"iron-ore": 148, "copper-ore": 82, "coal": 45, "iron-plate": 64},
               researched=["electronics", "automation-science-pack", "automation"])
    writer.emit("observation", 2, state=project_state(raw))
    writer.emit("goals", 3, goal="rocket_launch", target="rocket_launch", status="running",
                completed_goals={"stockpile_fuel": 100, "bootstrap_mining": 200})
    scores = {"coal-buffer/benefit": {"score": 1.62, "confidence": 0.9}, "coal-buffer/disruption": {"score": 0.21, "confidence": 0.8},
              "walk-coal/benefit": {"score": 0.7, "confidence": 0.6}, "candidate": {"probabilities": {"coal-buffer": 0.86, "walk-coal": 0.14}}}
    writer.emit("model_returned", 5, duration_ms=81)
    writer.emit("model_response", 5, answers=scores, usage={"total_tokens": 1843})
    writer.emit("controller_state", 2, plan=plan, status="running",
                pending={"action": "mine_coal", "dispatch": "returned", "polls": 1},
                decision={"plan_id": "coal-buffer", "source": "jev", "answers": scores, "utilities": {"coal-buffer": 0.83}})
    writer.emit("action", 6, action="mine_coal", parameters={"amount": 5})
    writer.emit("action_failed", 6, action="walk_to_coal")
    writer.emit("model_started", 5)
    playwright.expect(page.locator("#selected-plan")).to_have_text("coal-buffer")
    playwright.expect(page.locator("#thinking-status")).to_have_text("Jev is evaluating")
    playwright.expect(page.locator("#run-time")).not_to_have_text("Not connected")


def enter(state, page, writer):
    if state == "awaiting":
        page.wait_for_function("() => latest !== null")
        return
    populate(page, writer)
    if state == "stale":
        page.evaluate(STALE)
        playwright.expect(page.locator("#mission-freshness")).to_have_text("STALE / DISCONNECTED")
    elif state == "legacy":
        page.evaluate(LEGACY)
        playwright.expect(page.locator("#evidence-ticker")).to_have_count(1)
    elif state == "frozen":
        page.evaluate("document.querySelector('#freeze').click()")
        playwright.expect(page.locator("#mission-freshness")).to_have_text("FROZEN EVIDENCE")
    elif state == "inspector":
        page.locator("#inspect-plan").click()
        playwright.expect(page.locator("#inspector")).to_be_visible()
    elif state == "error":
        with writer.path.open("a") as stream:
            stream.write("not json\n")
        writer.seq += 1
        writer.emit("run_finished", 2, outcome="error")
        playwright.expect(page.locator("#connection")).to_have_text("Invocation ended")
        playwright.expect(page.locator("#notice")).to_contain_text("rejected")
        page.evaluate("events.close(); connected = false; refreshStatus()")
        playwright.expect(page.locator("#connection")).to_have_text("Reconnecting")


CASES = [("default", state) for state in ("awaiting", "populated", "stale", "error", "frozen", "inspector", "legacy")]
CASES += [("studio", state) for state in ("awaiting", "populated", "legacy", "stale", "error")]
CASES += [("overlay", state) for state in ("awaiting", "populated")]
CASES += [("tablet", "populated"), ("phone", "awaiting"), ("phone", "populated"), ("phone", "inspector"), ("phone", "legacy")]


@pytest.mark.parametrize("layout,state", CASES)
def test_layout_and_state_render_within_the_viewport(live, layout, state):
    page, writer, url, errors = live
    path, width, height = LAYOUTS[layout]
    page.set_viewport_size({"width": width, "height": height})
    page.goto(url + path)
    enter(state, page, writer)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if layout in ("studio", "overlay"):
        assert page.evaluate("getComputedStyle(document.body).backgroundColor") == "rgba(0, 0, 0, 0)"
    folder = os.environ.get("DASHBOARD_PREVIEW_DIR")
    if folder:
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.evaluate("document.fonts.ready")
        page.screenshot(path=str(Path(folder) / f"{layout}-{state}.png"), omit_background=True,
                        full_page=layout not in ("studio", "overlay") and state != "inspector")
    assert not errors
