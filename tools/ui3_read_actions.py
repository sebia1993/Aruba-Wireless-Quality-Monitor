"""T16: read the same local synthetic publication through the actual browser UI.

Count all synthetic SSH channel writes, including paging and startup, before and
after scope changes, history downloads, diagnostics, the CLI viewer and NOC.
No report contents or capture data leave the per-test temporary profile.
"""
from tools.ui3_routes import open_ap_mode, expand_ap_filters
from tools.ui3_routes import open_display_options, open_secondary
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from tools.ui3_overview_history_lazy import path_of

from tools.ui2_local_scale import local_server, paint, wait_for_desktop_collection, wire_counts


def contrast(cell):
    colors = cell.evaluate("""el => {
        let bg = el;
        while (bg && getComputedStyle(bg).backgroundColor === 'rgba(0, 0, 0, 0)') bg = bg.parentElement;
        return [getComputedStyle(el).color, getComputedStyle(bg).backgroundColor]
            .map(x => x.match(/[0-9]+/g).map(Number));
    }""")
    def luminance(rgb):
        assert len(rgb) == 3
        def linear(x):
            return x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4
        return sum(w * linear(c / 255) for w, c in zip((.2126, .7152, .0722), rgb))
    low, high = sorted(map(luminance, colors))
    return (high + .05) / (low + .05)


def verify():
    with tempfile.TemporaryDirectory() as temp, local_server(Path(temp) / "profile") as (devices, wires, url, token):
        fixture = os.environ.get("AWQM_BENCH_FIXTURE_DISK") == "1"
        if fixture:
            devices.operations.diagnostics._usage = lambda _: SimpleNamespace(total=500*2**30, free=100*2**30)
        devices.dispatch({"action": "quiet_collection", "enabled": False})
        started = time.monotonic()
        devices.dispatch({"action": "start_all"})
        wait_for_desktop_collection(devices,started,first_limit=45)
        before = wire_counts(wires)
        assert before["sessions"] == 4 and before["commands"] > 0
        errors, downloads = [], {}
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"))
            try:
                page = browser.new_page(viewport={"width": 1366, "height": 768}, accept_downloads=True)
                page.set_default_timeout(12000)
                page.on("pageerror", lambda error: errors.append(type(error).__name__))
                expected_expiry = []
                def console(msg):
                    if msg.type != "error":
                        return
                    if expected_expiry and "403" in msg.text and msg.location["url"].endswith("/api/desktop/devices"):
                        expected_expiry.append("403")
                    else:
                        errors.append("unexpected console error")
                page.on("console", console)
                startup_started = time.monotonic()
                startup = {"device_http": [], "overview_http": [], "document_http": None,
                           "js_errors": 0, "asset_failures": 0, "device_failures": 0,
                           "overview_requests": 0, "overview_failures": 0, "requests": {}, "finished": {}}
                overview_path = "/api/operations/overview"
                def observe_request(request):
                    path = path_of(request)
                    if path == overview_path:
                        startup["overview_requests"] += 1
                    if path in ("/api/desktop/devices", "/api/overview", overview_path,
                                "/static/diagnostic.js", "/static/unified.js") and path not in startup["requests"]:
                        startup["requests"][path] = round((time.monotonic()-startup_started)*1000)

                def observe_finished(request):
                    path = path_of(request)
                    if path in startup["requests"] and path not in startup["finished"]:
                        startup["finished"][path] = round((time.monotonic()-startup_started)*1000)
                def observe_response(response):
                    path = path_of(response.request)
                    key = {"/api/desktop/devices":"device_http", overview_path:"overview_http"}.get(path)
                    if key and len(startup[key]) < 16:
                        startup[key].append(response.status)
                    if path.startswith("/static/") and response.status >= 400:
                        startup["asset_failures"] += 1
                def observe_failed(request):
                    path = path_of(request)
                    if path == overview_path:
                        startup["overview_failures"] += 1
                    elif path == "/api/desktop/devices":
                        startup["device_failures"] += 1
                    elif path.startswith("/static/"):
                        startup["asset_failures"] += 1
                def observe_error(_):
                    startup["js_errors"] += 1
                page.on("request", observe_request)
                page.on("requestfinished", observe_finished)
                page.on("response", observe_response)
                page.on("requestfailed", observe_failed)
                page.on("pageerror", observe_error)
                page.bring_to_front()
                document = page.goto(url + "/#settings=" + token)
                startup["document_http"] = document.status if document is not None else None
                # Product does not start read polling in a hidden background
                # tab. A normal foreground tab is the qualification fixture;
                # observe real visibility, never spoof document.hidden.
                page.bring_to_front()
                startup["visibility"] = page.evaluate("document.visibilityState")
                page.wait_for_function("document.visibilityState === 'visible' && typeof window.awqmRefreshDevices === 'function'")
                cards = page.locator(".controller-card")
                try:
                    expect(cards).to_have_count(4)
                except AssertionError:
                    init = page.evaluate("""() => ({
                        ready: document.readyState,
                        refresh_devices: typeof window.awqmRefreshDevices === "function",
                        refresh_overview: typeof window.awqmRefreshOverview === "function",
                        settings_fragment_present: location.hash.startsWith("#settings="),
                    })""")
                    print("Startup fixture evidence:", json.dumps({
                        **startup, **init, "cards": cards.count(), "content": page.locator("#content").count(),
                        "navigation": page.locator("#nav").count(), "sessions": before["sessions"],
                        "overview_screen": page.locator('body[data-screen="overview"]').count() == 1,
                        "visibility": page.evaluate("document.visibilityState"),
                        "content_busy": page.locator("#content").get_attribute("aria-busy") == "true",
                    }), flush=True)
                    raise
                finally:
                    page.remove_listener("request", observe_request)
                    page.remove_listener("requestfinished", observe_finished)
                    page.remove_listener("response", observe_response)
                    page.remove_listener("requestfailed", observe_failed)
                    page.remove_listener("pageerror", observe_error)
                page.locator("#global-wlc").select_option("WLC-1")
                expect(page.locator('.controller-card[data-filter-match="false"]')).to_have_count(3)
                expect(cards).to_have_count(4)
                page.locator('[data-controller="WLC-1"].controller-card').click()
                expect(page.locator("#detailBody")).to_contain_text("논리 멤버십")
                page.get_by_role("button", name="AP 보기", exact=True).click()
                open_ap_mode(page, "radios")
                expect(page.locator("#obs-hub-wlc")).to_have_value("WLC-1")
                expand_ap_filters(page)
                page.locator('[data-operator-band="5GHz"]').click()
                query = page.locator("#obs-hub-query")
                query.fill("DEMO-AP-0001")
                query.press("Enter")
                radio = page.locator('.obs-hub-body [data-focus-key^="radio-"]')
                expect(radio).to_have_count(1)
                expect(radio).to_have_text("DEMO-AP-0001")
                radio.click()
                page.locator("#detailBody").get_by_role("button", name="이력 조회", exact=True).click()
                for ext in ("csv", "html"):
                    with page.expect_download() as result:
                        page.locator("#detailBody").get_by_text(ext.upper() + " 다운로드", exact=True).click()
                    file = result.value
                    assert file.suggested_filename == "awqm-diagnostic-history." + ext
                    assert file.failure() is None and file.path().stat().st_size > 0
                    downloads[ext] = file.path().stat().st_size
                page.keyboard.press("Escape")
                expect(page.locator("#detail")).to_be_hidden()
                open_secondary(page, "diagnostics")
                page.locator("#diag-wlc-filter").select_option("WLC-1")
                opener = page.locator('#diag-source-results [data-slot="WLC-1"][data-command="show ap radio-summary"] .diag-raw-open')
                opener.click()
                expect(page.locator("#capture-view")).to_be_visible()
                for i, selector in enumerate(("pre.cli-raw-output", ".normalized-body", "table tbody tr")):
                    page.locator("#capture-stages button").nth(i).click()
                    expect(page.locator("#capture-data > details:visible")).to_have_count(1)
                    stage = page.locator("#capture-data " + selector).filter(has_text="DEMO-AP-0001").first
                    expect(stage).to_be_visible()
                expect(page.locator("#capture-meta")).to_contain_text("show ap radio-summary")
                contrasts = {}
                for mode in ("dark", "light", "system"):
                    assert (page.locator("html").get_attribute("data-theme") or "system") == mode
                    for os_theme in ("dark", "light"):
                        page.emulate_media(color_scheme=os_theme)
                        for parity in ("even", "odd"):
                            cell = page.locator(f".capture-parsed tbody tr:nth-child({parity}) td").first
                            expect(cell).to_be_visible()
                            key = f"{mode}/{os_theme}/{parity}"
                            contrasts[key] = round(contrast(cell), 3)
                            assert contrasts[key] >= 4.5, (key, contrasts[key])
                    if mode=="dark":
                        page.locator("#theme-toggle").evaluate("button => button.click()")
                    elif mode=="light":
                        # The modal owns focus. Change the actual display preference, then reopen
                        # the same publication and parsed stage before measuring system contrast.
                        page.keyboard.press("Escape")
                        expect(page.locator("#capture-view")).to_be_hidden()
                        open_display_options(page).locator("#v15-display-theme").locator('[data-setting-value="system"]').click()
                        open_secondary(page, "diagnostics")
                        page.locator("#diag-wlc-filter").select_option("WLC-1")
                        opener.click()
                        page.locator("#capture-stages button").nth(2).click()
                        expect(page.locator("#capture-data table tbody tr").first).to_be_visible()
                page.keyboard.press("Escape")
                expect(page.locator("#capture-view")).to_be_hidden()
                page.locator("#nav [data-view=overview]").click()
                expect(cards).to_have_count(4)
                page.locator("#noc-mode").click()
                expect(page.locator("body")).to_have_attribute("data-screen", "noc")
                expect(page.locator("#content .operator-noc-signal")).to_be_visible()
                expect(cards).to_have_count(0)
                page.locator("#noc-detail-mode").click()
                expect(page.locator("#noc-detail-mode")).to_have_attribute("aria-pressed", "true")
                expect(cards).to_have_count(4)
                page.locator("#noc-mode").click()
                expect(page.locator("body")).to_have_attribute("data-screen", "overview")
                paint(page)
                assert not errors, errors
                expected_expiry.append("inject")
                page.route("**/api/desktop/devices", lambda r: r.fulfill(status=403,
                           content_type="application/json", body='{"error":"session expired"}'))
                page.evaluate("window.awqmRefreshDevices()")
                expect(page.locator("#content")).to_contain_text("인증 만료")
                expect(page.locator("#scope-bar")).to_be_hidden()
                expect(page.locator("#global-wlc option")).to_have_count(1)
                expect(page.locator("#scope-summary")).to_be_empty()
                assert not errors, errors
            finally:
                browser.close()
        after = wire_counts(wires)
        assert before == after, (before, after)
        return {"synthetic": True, "disk_simulated": fixture, "wire_before": before, "wire_after": after,
                "additional_ssh": 0, "report_bytes": downloads, "capture_stages": 3, "contrast": contrasts, "browser_errors": errors,
                "elapsed_seconds": round(time.monotonic() - started, 3)}


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
