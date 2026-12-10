"""Manual solve dashboard view with every request intercepted; no live gateway."""
import base64
from pathlib import Path
from urllib.parse import urlsplit

import pytest


ASSETS = Path(__file__).resolve().parents[1] / "zcode_gateway/dashboard/assets"

# 1x1 transparent PNG: the stage is sized from `geo`, the image only has to decode.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")

GEO = {"bgw": 300, "bgh": 150, "pw": 120, "ph": 60, "left": 30, "top": 40, "px": 40,
       "crop": {"x": 60, "y": 60, "w": 50, "h": 50}}


def session(pid=1, state="LIVE"):
    return {"sid": "s1", "state": state, "pid": pid if state == "LIVE" else None,
            "states": [{"state": "SPAWNING", "ts": 1.0}, {"state": "LOADING", "ts": 1.5},
                       {"state": "LIVE", "ts": 2.0}],
            "mode": "signup", "activated": False, "email": "solver@example.test",
            "name": "Solver One", "exit": "Psiphon · US (US)", "exit_key": "psiphon:US:1",
            "age": 20, "age_left": 580, "ipv4": "203.0.113.7", "wrong_drags": 1,
            "env_fails": 0, "signup_posted": False, "error": None,
            "bg_url": f"/img/s1/{pid}/bg.png", "piece_url": f"/img/s1/{pid}/piece.png",
            "geo": dict(GEO), "born": 1.0, "library_id": "abc123"}


def snapshot(pid=1, state="LIVE"):
    # A puppet with no published puzzle (pid/bg absent) must not render as a
    # dummy card; it is included here on purpose.
    dummy = dict(session(None, "LOADING"), sid="s-dummy", email="dummy@example.test")
    return {"now": 2.0, "ver": "test", "pool_cap": 10, "dry_run": False,
            "max_session_s": 600, "finish_gap": 900,
            "sessions": [session(pid, state), dummy],
            "finish_q": [{"email": "banked@example.test", "name": "Banked", "not_before": 2.0,
                          "attempts": 2, "queued_at": 1.0, "exit": "Psiphon · US (US)",
                          "state": "queued", "eligible_in": 0}],
            "stats": {"solved": 12, "wrong": 2, "env_fails": 1, "banked": 4, "finished": 3},
            "history": [{"ts": 1.0, "event": "card", "email": "solver@example.test",
                         "pid": 1, "library_id": "abc123"}],
            "library": {"puzzles": 5, "solved": 3, "labeled": 0},
            "exits": {"total": 4, "blocked": 0}, "activated_emails": []}


def status(state="stopped"):
    return {"state": state, "detail": "", "pid": 1234 if state == "running" else None,
            "port": 8791 if state == "running" else None, "since": 1.0, "exit_code": None,
            "config": {"port": 0, "pool_cap": 0, "dry_run": False},
            "effective_pool_cap": 10,
            "ip_sources": [],
            "ip_source_options": [
                {"value": "pool", "label": "Proxy pool", "count": 3, "available": True},
                {"value": "pin", "label": "Pinned proxy", "count": 0, "available": False},
                {"value": "psiphon", "label": "Psiphon", "count": 1, "available": True},
                {"value": "surfshark", "label": "Surfshark", "count": 0, "available": False},
            ],
            "recommendation": {"cap": 10, "total_gb": 16.0, "available_gb": 8.0,
                               "budget_gb": 7.5, "warning": ""},
            "chrome": {"ok": True, "path": "/chrome"}, "exits": 4,
            "log_tail": ["[manual-solve] listening on 8791"]}


def launch_browser(runtime, playwright):
    """Playwright's Chromium, else the installed Google Chrome, else skip."""
    try:
        return runtime.chromium.launch()
    except playwright.Error:
        pass
    try:
        return runtime.chromium.launch(channel="chrome")
    except playwright.Error as exc:
        pytest.skip("No Playwright Chromium or Google Chrome available: " + str(exc))


def test_manual_solve_mocked_browser(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    current = status()
    snap = snapshot()
    calls, errors, unexpected = [], [], []
    fail = {"status": False, "state": False, "stale": False}
    hold = {"bg": False}
    held = []

    def handle(route):
        request = route.request
        path = urlsplit(request.url).path
        body = request.post_data_json if request.method != "GET" else None
        if path == "/admin/dash/solver/status":
            if fail["status"]:
                route.fulfill(status=503, json={"detail": "Fixture offline"})
                return
            route.fulfill(json=current)
        elif path == "/admin/dash/solver/state":
            calls.append((request.method, path, body))
            if fail["state"]:
                route.fulfill(status=503, json={"detail": "the manual solve service is not running"})
                return
            route.fulfill(json=snap)
        elif path == "/admin/dash/solver/config":
            calls.append((request.method, path, body))
            current["config"].update({"port": body["port"], "pool_cap": body["pool_cap"]})
            current["ip_sources"] = body.get("ip_sources", current.get("ip_sources", []))
            route.fulfill(json={"port": body["port"], "pool_cap": body["pool_cap"],
                                "ip_sources": current["ip_sources"],
                                "effective_pool_cap": body["pool_cap"] or 10})
        elif path == "/admin/dash/solver/start":
            calls.append((request.method, path, body))
            current.update(status("running"))
            route.fulfill(json=current)
        elif path == "/admin/dash/solver/stop":
            calls.append((request.method, path, body))
            current.update(status("stopped"))
            route.fulfill(json=current)
        elif path == "/admin/dash/solver/solve":
            calls.append((request.method, path, body))
            if fail["stale"]:
                route.fulfill(status=409, json={"error": "stale pid", "current_pid": 2})
                return
            route.fulfill(json={"ok": True, "code": "T001", "dx": 41.5, "hole_pct": 61.2,
                                "requested_dx": body["dx"], "env": False, "pid": body["pid"],
                                "library": {"puzzles": 5, "solved": 4, "labeled": 0}})
        elif path in ("/admin/dash/solver/skip", "/admin/dash/solver/abandon"):
            calls.append((request.method, path, body))
            route.fulfill(json={"ok": True})
        elif path.startswith("/admin/dash/solver/img/"):
            if hold["bg"] and path.endswith("/bg"):
                held.append(route)
                return
            route.fulfill(body=PNG, content_type="image/png")
        elif path.startswith("/assets/"):
            target = ASSETS / path.removeprefix("/assets/")
            route.fulfill(body=target.read_text(encoding="utf-8"),
                          content_type="text/css" if path.endswith(".css") else "text/javascript")
        elif path == "/":
            route.fulfill(body='''<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="stylesheet" href="/assets/css/tokens.css"><link rel="stylesheet" href="/assets/css/base.css">
<link rel="stylesheet" href="/assets/css/components.css"><main id="root" style="padding:16px;max-width:1100px"></main>
<script type="module">import {createManualSolve} from '/assets/js/views/manual-solve.js';
window.controller = new AbortController();
window.view = createManualSolve({signal: controller.signal});
document.querySelector('#root').append(view.node);</script>''', content_type="text/html")
        else:
            unexpected.append(request.url)
            route.abort()

    def endpoint(name):
        return lambda request: urlsplit(request.url).path.endswith(name)

    with playwright.sync_playwright() as runtime:
        browser = launch_browser(runtime, playwright)
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", handle)
        page.goto("http://manual.test/")

        # Empty state before start; the service reports stopped.
        page.get_by_text("Start Manual solve to open captcha cards.", exact=True).wait_for()
        start = page.get_by_role("button", name="Start", exact=True)
        stop = page.get_by_role("button", name="Stop", exact=True)
        assert start.is_enabled() and stop.is_disabled()

        # IP source chips mirror the saved selection and show live counts.
        chips = page.locator(".solve-view .ip-line")
        assert "Proxy pool (3)" in chips.inner_text()
        assert "Psiphon (1)" in chips.inner_text()
        surfshark = page.locator(".ip-line .chip", has_text="Surfshark").locator("input")
        assert surfshark.is_checked()
        surfshark.evaluate(
            "node => { node.checked = false; node.dispatchEvent(new Event('change', {bubbles: true})); }")
        assert not surfshark.is_checked()

        # Start posts, then the running status renders a captured card.
        hold["bg"] = True
        with page.expect_request(endpoint("/start")):
            start.click()
        page.locator(".solve-card").wait_for()
        # the SPAWNING/LOADING puppet is filtered out: only the real puzzle is a card
        assert page.locator(".solve-card").count() == 1
        assert "port 8791" in page.locator(".solve-service__meta").inner_text()
        assert "solver@example.test" in page.locator(".solve-card").inner_text()
        assert "Psiphon · US (US)" in page.locator(".solve-card").inner_text()
        assert not start.is_enabled()
        assert page.locator(".ip-line .chip", has_text="Psiphon").locator("input").is_disabled()

        # A card with reserved geometry but no decoded image shows the loading
        # placeholder inside the reserved stage, never a blank dark box.
        page.get_by_text("loading a puzzle…", exact=True).wait_for()

        # The stage reserves the real background geometry before the image decodes.
        assert page.locator(".solve-stage").evaluate("n => n.style.aspectRatio") == "300 / 150"

        hold["bg"] = False
        for route in held:
            route.fulfill(body=PNG, content_type="image/png")
        page.get_by_text("loading a puzzle…", exact=True).wait_for(state="hidden")
        page.locator(".solve-stage__piece").wait_for(state="visible")

        # The piece is sized as a fraction of the stage, not from its natural size.
        stage_box = page.locator(".solve-stage").evaluate("n => ({w: n.clientWidth, h: n.clientHeight})")
        piece_box = page.locator(".solve-stage__piece").evaluate("n => n.getBoundingClientRect().toJSON()")
        assert piece_box["width"] == pytest.approx(stage_box["w"] * GEO["pw"] / GEO["bgw"], abs=1)
        assert piece_box["height"] == pytest.approx(stage_box["h"] * GEO["ph"] / GEO["bgh"], abs=1)

        # The service log is visible by default and appends without duplicating.
        page.get_by_text("[manual-solve] listening on 8791", exact=True).wait_for()
        current["log_tail"] = current["log_tail"] + ["card s1: puzzle ready"]
        page.evaluate("view.refresh()")
        page.get_by_text("card s1: puzzle ready", exact=True).wait_for()
        assert page.locator(".logpane__line").count() == 2
        page.evaluate("view.refresh()")
        assert page.locator(".logpane__line").count() == 2

        # The log panel collapses, stays collapsed across polls, and keeps
        # appending lines while hidden.
        logToggle = page.locator(".solve-log-toggle")
        assert logToggle.get_attribute("aria-expanded") == "true"
        logToggle.click()
        assert logToggle.get_attribute("aria-expanded") == "false"
        assert page.locator(".logpane").is_hidden()
        current["log_tail"] = current["log_tail"] + ["card s1: verdict T001"]
        page.evaluate("view.refresh()")
        assert page.locator(".logpane").is_hidden()
        logToggle.click()
        page.get_by_text("card s1: verdict T001", exact=True).wait_for()
        assert page.locator(".logpane__line").count() == 3

        # The timeline is expanded by default; the state badge and the
        # "timeline" toggle drive the same panel and stay in sync.
        toggle = page.locator(".solve-timeline-toggle")
        badge = page.locator(".solve-badge-toggle")
        timeline = page.locator(".solve-timeline")
        assert toggle.get_attribute("aria-expanded") == "true"
        assert badge.get_attribute("aria-expanded") == "true"
        assert timeline.is_visible()
        rows = page.locator(".solve-timeline__row")
        assert rows.count() == 3
        assert rows.nth(0).inner_text().startswith("LIVE")
        assert rows.nth(2).inner_text().startswith("SPAWNING")

        badge.click()
        assert timeline.is_hidden()
        assert toggle.get_attribute("aria-expanded") == "false"
        assert badge.get_attribute("aria-expanded") == "false"
        badge.click()
        assert timeline.is_visible()
        assert toggle.get_attribute("aria-expanded") == "true"

        toggle.focus()
        page.keyboard.press("Enter")
        assert timeline.is_hidden()
        assert badge.get_attribute("aria-expanded") == "false"
        page.evaluate("view.refresh()")          # the collapse survives a poll
        assert timeline.is_hidden()
        assert badge.get_attribute("aria-expanded") == "false"
        toggle.click()
        assert timeline.is_visible()

        # Dragging the piece updates the dx readout, the visible piece and the
        # drag handle by the same rendered distance.
        piece = page.locator(".solve-piecewrap")
        stage_w = page.locator(".solve-stage").evaluate("n => n.clientWidth")
        piece_left_before = page.locator(".solve-stage__piece").evaluate(
            "n => n.getBoundingClientRect().left")
        wrap_left_before = piece.evaluate("n => n.getBoundingClientRect().left")
        bg_box_before = page.locator(".solve-stage__bg").bounding_box()
        box = piece.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.down()
        page.mouse.move(box["x"] + box["width"] / 2 + 30, box["y"] + box["height"] / 2, steps=3)
        # mid-drag: the piece follows, the background must not move at all
        mid_piece = page.locator(".solve-stage__piece").evaluate("n => n.getBoundingClientRect().left")
        mid_bg = page.locator(".solve-stage__bg").bounding_box()
        assert mid_piece > piece_left_before
        assert mid_bg == bg_box_before
        page.mouse.move(box["x"] + box["width"] / 2 + 60, box["y"] + box["height"] / 2, steps=3)
        page.mouse.up()
        end_bg = page.locator(".solve-stage__bg").bounding_box()
        assert end_bg == bg_box_before
        dx_readout = page.locator(".solve-dx__val")
        dragged = float(dx_readout.inner_text())
        assert dragged > 0
        expected_shift = dragged * stage_w / GEO["bgw"]
        piece_shift = page.locator(".solve-stage__piece").evaluate(
            "n => n.getBoundingClientRect().left") - piece_left_before
        wrap_shift = piece.evaluate("n => n.getBoundingClientRect().left") - wrap_left_before
        assert piece_shift == pytest.approx(expected_shift, abs=1)
        assert wrap_shift == pytest.approx(expected_shift, abs=1)

        # The fine-tune arrow under the puzzle nudges the same dx by dragging.
        arrow = page.locator(".solve-fine__arrow")
        dx_before_fine = float(dx_readout.inner_text())
        arrow_left_before = arrow.bounding_box()["x"]
        abox = arrow.bounding_box()
        page.mouse.move(abox["x"] + abox["width"] / 2, abox["y"] + abox["height"] / 2)
        page.mouse.down()
        page.mouse.move(abox["x"] + abox["width"] / 2 + 25, abox["y"] + abox["height"] / 2, steps=4)
        page.mouse.up()
        dx_after_fine = float(dx_readout.inner_text())
        assert dx_after_fine == pytest.approx(dx_before_fine + 25 * GEO["bgw"] / stage_w, abs=2)
        assert arrow.bounding_box()["x"] > arrow_left_before
        dragged = dx_after_fine        # the later POST assertion compares against the final dx

        # Pressing the handle must not bubble to the stage's click-to-place.
        before_press = float(dx_readout.inner_text())
        box = piece.bounding_box()
        page.mouse.move(box["x"] + 3, box["y"] + 3)
        page.mouse.down()
        page.mouse.up()
        assert float(dx_readout.inner_text()) == before_press

        # Submit posts {sid, pid, dx} and renders the verdict.
        submit = page.locator(".solve-card").get_by_role("button", name="Submit", exact=True)
        with page.expect_request(endpoint("/solve")):
            submit.click()
        page.get_by_text("PASSED T001", exact=False).wait_for()
        posted = [call for call in calls if call[1].endswith("/solve")][-1][2]
        assert posted["sid"] == "s1" and posted["pid"] == 1
        # the readout rounds dx to one decimal; the POST carries the exact value
        assert posted["dx"] == pytest.approx(dragged, abs=0.1)
        assert "landed 41.5 css px" in page.locator(".solve-card__result").inner_text()

        # Keyboard: ArrowRight +1, Shift+ArrowRight +5, Enter submits again.
        page.locator(".solve-card").focus()
        before = float(dx_readout.inner_text())
        page.keyboard.press("ArrowRight")
        assert float(dx_readout.inner_text()) == pytest.approx(before + 1)
        page.keyboard.press("Shift+ArrowRight")
        assert float(dx_readout.inner_text()) == pytest.approx(before + 6)
        with page.expect_request(endpoint("/solve")):
            page.keyboard.press("Enter")

        # A 409 renders the stale message.
        fail["stale"] = True
        with page.expect_request(endpoint("/solve")):
            submit.click()
        page.get_by_text("stale card — replaced", exact=True).wait_for()
        fail["stale"] = False

        # A new pid resets dx and clears the result.
        snap = snapshot(pid=2)
        page.evaluate("view.refresh()")
        page.wait_for_function("document.querySelector('.solve-dx__val').textContent === '0.0'")
        assert page.locator(".solve-card__result").inner_text() == ""

        page.screenshot(path=str(tmp_path / "manual-solve-desktop.png"), full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=str(tmp_path / "manual-solve-mobile.png"), full_page=True)
        page.set_viewport_size({"width": 1280, "height": 1000})

        # Skip and Abandon post their session id.
        with page.expect_request(endpoint("/skip")):
            page.locator(".solve-card").get_by_role("button", name="Skip", exact=True).click()
        page.get_by_text("Card skipped", exact=True).wait_for()
        with page.expect_request(endpoint("/abandon")):
            page.locator(".solve-card").get_by_role("button", name="Abandon", exact=True).click()
        page.get_by_text("Session abandoned", exact=True).wait_for()
        assert any(call[1].endswith("/skip") and call[2] == {"sid": "s1"} for call in calls)
        assert any(call[1].endswith("/abandon") and call[2] == {"sid": "s1"} for call in calls)

        # Pool range 0 means Auto (recommendation), and Save PUTs the draft.
        page.get_by_text("Recommended: 10 for 8 GiB free right now", exact=False).wait_for()
        assert page.locator(".solve-pool__value").inner_text() == "Auto (10)"
        page.locator("#solve-pool-range").evaluate(
            "node => { node.value = '3'; node.dispatchEvent(new Event('input', {bubbles: true})); }")
        assert page.locator(".solve-pool__value").inner_text() == "3 browsers"
        with page.expect_request(endpoint("/config")):
            page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Manual solve settings saved", exact=True).wait_for()
        saved = [call for call in calls if call[1].endswith("/config")][-1]
        assert saved[0] == "PUT" and saved[2] == {
            "port": 0, "pool_cap": 3, "ip_sources": ["pool", "pin", "psiphon"]}

        # Stop confirms first, then posts.
        stop.click()
        modal = page.locator(".modal")
        modal.wait_for()
        assert "Stop Manual solve?" in modal.inner_text()
        with page.expect_request(endpoint("/stop")):
            modal.get_by_role("button", name="Stop", exact=True).click()
        page.get_by_text("Manual solve stopped", exact=True).wait_for()

        # A 503 status renders the error banner instead of crashing.
        fail["status"] = True
        page.evaluate("view.refresh()")
        page.get_by_text("Manual solve status unavailable:", exact=False).wait_for()

        assert not errors
        assert not unexpected
        browser.close()
