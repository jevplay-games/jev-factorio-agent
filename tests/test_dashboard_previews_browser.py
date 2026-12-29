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


# Every visible text run against the nearest opaque background behind it (WCAG 2.x AA).
LOW_CONTRAST = """() => {
    const rgba = (value) => { const n = value.match(/[\\d.]+/g).map(Number); return n.length < 4 ? [...n, 1] : n; };
    const light = ([r, g, b]) => [r, g, b].map((v) => v / 255)
        .map((v) => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
        .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
    const failures = [];
    const root = document.querySelector("dialog[open]") || document.body;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
        const node = walker.currentNode, element = node.parentElement;
        if (!node.textContent.trim() || !element.getClientRects().length || !element.checkVisibility({visibilityProperty: true})
            || element.closest(".visually-hidden, script, style, button:disabled, option")) continue;
        const style = getComputedStyle(element);
        let behind = element, back = null;
        for (; behind && !back; behind = behind.parentElement) {
            const color = rgba(getComputedStyle(behind).backgroundColor);
            if (color[3] === 1) back = color;
        }
        const label = `${element.className || element.id || element.tagName}: ${node.textContent.trim().slice(0, 40)}`;
        if (!back) { failures.push(`no background behind ${label}`); continue; }
        const a = light(rgba(style.color)), b = light(back), size = parseFloat(style.fontSize);
        const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
        const large = size >= 24 || size >= 18.66 && Number(style.fontWeight) >= 700;
        if (ratio < (large ? 3 : 4.5)) failures.push(`${ratio.toFixed(2)} ${label}`);
    }
    return failures;
}"""


# Text or controls cut off by a window edge. Scrolling regions and ellipsised labels are deliberate.
CLIPPED = """() => [...document.querySelectorAll('.panel, .game-stage, .topbar, .panel-heading, .capture-card')]
    .filter((box) => box.checkVisibility({visibilityProperty: true}))
    .flatMap((box) => {
        const edge = box.getBoundingClientRect();
        return [...box.querySelectorAll('h1, h2, p, button, select, strong, .tag, .eyebrow, .mono')].filter((node) => {
            if (!node.checkVisibility({visibilityProperty: true}) || node.closest('.table-scroll, .inventory, .visually-hidden, .research-strip')) return false;
            const at = node.getBoundingClientRect();
            return at.width && (at.left < edge.left - 1 || at.right > edge.right + 1);
        }).map((node) => `${box.className}: ${node.id || node.className || node.textContent.trim().slice(0, 40)}`);
    })"""


CASES = [("default", state) for state in ("awaiting", "populated", "stale", "error", "frozen", "inspector", "legacy")]
CASES += [("studio", state) for state in ("awaiting", "populated", "legacy", "stale", "error")]
CASES += [("overlay", state) for state in ("awaiting", "populated")]
CASES += [("tablet", "populated"), ("phone", "awaiting"), ("phone", "populated"), ("phone", "inspector"), ("phone", "legacy")]


@pytest.mark.parametrize("layout,state", CASES)
def test_layout_and_state_fit_the_viewport_with_readable_text(live, layout, state):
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
    assert page.evaluate(CLIPPED) == []
    assert page.evaluate(LOW_CONTRAST) == []
    assert not errors


@pytest.mark.parametrize("layout,width", [("default", 1440), ("phone", 390)])
def test_keyboard_reaches_every_control_with_a_visible_ring(live, layout, width):
    page, writer, url, errors = live
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(url)
    populate(page, writer)
    expected = page.evaluate("""() => [...document.querySelectorAll('button:not(:disabled), select, a[href], summary')]
        .filter((node) => node.checkVisibility({visibilityProperty: true}) && !node.closest('dialog')).length""")
    reached, page_focus = set(), "document.activeElement"
    for _ in range(expected + 20):
        page.keyboard.press("Tab")
        stop = page.evaluate(f"""() => {{
            const node = {page_focus};
            if (!node || node === document.body) return null;
            const style = getComputedStyle(node);
            const rgb = (value) => value.match(/[\\d.]+/g).slice(0, 3).join();
            let behind = node.parentElement;
            while (behind && /, 0\\)$/.test(getComputedStyle(behind).backgroundColor)) behind = behind.parentElement;
            node.dataset.stop ||= String(document.querySelectorAll('[data-stop]').length + 1);
            return {{stop: node.dataset.stop, control: node.matches('button, select, a, summary'), name: node.id || node.className || node.textContent,
                    ring: style.outlineStyle === 'solid' && parseFloat(style.outlineWidth) >= 2,
                    distinct: rgb(style.outlineColor) !== rgb(getComputedStyle(behind || document.body).backgroundColor)}};
        }}""")
        if stop is None:
            break
        assert stop["ring"] and stop["distinct"], stop
        if stop["control"]:
            reached.add(stop["stop"])
    assert len(reached) == expected
    assert not errors


def test_stale_and_unknown_evidence_never_keeps_a_ready_colour(live):
    page, writer, url, errors = live
    page.goto(url)
    colour = "node => getComputedStyle(node).backgroundColor"
    page.wait_for_function("() => latest !== null")
    playwright.expect(page.locator("#launch-headline")).to_have_text("Launch evidence unavailable")
    observed = "rgb(21, 90, 128)"
    assert page.locator(".mission-gate .mission-status").first.evaluate(colour) != observed
    populate(page, writer)
    gate = page.locator(".mission-gate.observed .mission-status").first
    playwright.expect(gate).to_have_css("background-color", observed)
    playwright.expect(page.locator("#connection-led")).to_have_css("background-color", observed)
    page.evaluate(STALE)
    assert observed not in page.locator(".mission-gate .mission-status").evaluate_all(
        "nodes => nodes.map((node) => getComputedStyle(node).backgroundColor)")
    assert page.locator("#connection-led").evaluate(colour) != observed
    assert not errors


def test_brand_fonts_load_locally_and_motion_stops_on_request(live):
    page, writer, url, errors = live
    requests = []
    page.on("request", lambda request: requests.append(request.url))
    page.goto(url)
    populate(page, writer)
    page.evaluate("document.fonts.ready")
    assert page.evaluate("[...document.fonts].map((font) => `${font.family} ${font.status}`).sort()") == ["Inter loaded", "VT323 loaded"]
    assert all(request.startswith((url, "blob:")) for request in requests)
    moving = "() => document.getAnimations().filter((animation) => animation.playState === 'running').length"
    assert page.evaluate(moving) == 0
    page.emulate_media(reduced_motion="no-preference")
    page.wait_for_function(moving)
    assert not errors
