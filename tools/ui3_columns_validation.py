"""Synthetic Chromium checks of UI 3 observation tabs, table preferences and expired scopes."""
import json
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture
from tools.ui3_observation_regressions import check_desktop, check_service_storage


def check_observations(browser, url):
    context = browser.new_context(viewport={"width": 911, "height": 512})
    try:
        page = context.new_page()
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        page.locator('#nav [data-view="observations"]').click()
        tabs = page.locator("#obs-hub [role=tab]")
        expect(tabs).to_have_text(["WLC", "AP", "Radio", "RF 클러스터 분석", "SSID·BSSID", "단말"])
        scope = page.locator("#obs-hub-wlc")
        scope.select_option("WLC-1")
        expect(page.locator("#global-wlc")).to_have_value("WLC-1")
        page.locator('#nav [data-view="diagnostics"]').click()
        expect(page.locator("#diag-wlc-filter")).to_have_value("WLC-1")
        page.locator("#diag-wlc-filter").select_option("")
        expect(page.locator("#global-wlc")).to_have_value("")
        page.locator('#nav [data-view="observations"]').click()
        expect(scope).to_have_value("")
        tabs.first.focus()
        tabs.first.press("ArrowRight")
        expect(tabs.nth(1)).to_be_focused()
        tabs.nth(1).press("ArrowRight")
        expect(tabs.nth(2)).to_be_focused()
        radio = page.locator('#obs-hub table[data-column-schema="obs-radios"]')
        expect(radio.locator("tbody tr")).to_have_count(50)
        expect(radio.locator("thead th", has_text="NF dBm")).to_be_hidden()
        expect(radio.locator("thead th", has_text="관측 상태")).to_be_visible()
        query = page.locator("#obs-hub-query")
        query.fill("DEMO-BROWSER-0001")
        query.press("Enter")
        expect(radio.locator("tbody tr")).to_have_count(1)
        page.locator("#obs-tab-ssids").click()
        expect(query).to_have_value("")
        expect(page.locator("#obs-hub-band option")).to_have_text(["전체", "2.4 GHz", "5 GHz", "6 GHz", "미확인"])
        expect(page.locator("#obs-hub-ssid")).to_be_attached()
        page.locator("#obs-tab-client").click()
        expect(page.locator(".obs-capability-card")).to_be_visible()
        tabs.nth(2).click()
        expect(query).to_have_value("DEMO-BROWSER-0001")
        expect(radio.locator("tbody tr")).to_have_count(1)
        # A late reply for an earlier term cannot replace a newer query.
        delayed = []

        def delay_old(route):
            source = route.request.post_data_json["source"]
            if source.startswith("/api/radios?") and "DEMO-BROWSER-0002" in source:
                delayed.append(route)
            else:
                route.continue_()

        page.route("**/api/desktop/analysis", delay_old)
        with page.expect_request(lambda request: request.url.endswith("/api/desktop/analysis")
                                 and "DEMO-BROWSER-0002" in request.post_data_json["source"]):
            query.fill("DEMO-BROWSER-0002")
            query.press("Enter")
        query.fill("DEMO-BROWSER-0003")
        query.press("Enter")
        expect(radio.locator("tbody tr")).to_have_count(1)
        expect(radio.locator("tbody tr")).to_contain_text("DEMO-BROWSER-0003")
        assert delayed, "missing delayed request"
        for route in delayed:
            with page.expect_response(lambda response: response.url.endswith("/api/desktop/analysis")
                                      and "DEMO-BROWSER-0002" in response.request.post_data_json["source"]):
                route.fulfill(response=route.fetch())
        page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        expect(radio.locator("tbody tr")).to_contain_text("DEMO-BROWSER-0003")
        page.unroute("**/api/desktop/analysis", delay_old)
        assert not errors, errors
    finally:
        context.close()


def check_desktop_profile(browser, root, view):
    # Use separate browser profiles and independently allocated loopback ports.
    # Browser storage alone must not satisfy a desktop restart.
    for first in (True, False):
        with server(root) as (url, token, devices), patch.object(devices.operations.diagnostics, "view", return_value=view):
            context = browser.new_context()
            try:
                page = context.new_page()
                page.set_default_timeout(6000)
                held = []

                def hold_profile(route):
                    if route.request.post_data_json["action"] == "display_preferences":
                        held.append(route)
                    else:
                        route.continue_()

                if first:
                    page.route("**/api/desktop/devices", hold_profile)
                page.goto(url + "#settings=" + token)
                page.locator('#nav [data-view="observations"]').click()
                page.locator('[data-obs-tab="radios"]').click()
                button = page.locator('.column-settings[data-schema="obs-radios"]')
                noise = page.locator('table[data-column-schema="obs-radios"] th', has_text="NF dBm")
                expect(noise).to_be_attached()
                if first:
                    expect(button).to_be_disabled()
                    assert len(held) == 1
                    held.pop().continue_()
                    expect(button).to_be_enabled()
                    expect(noise).to_be_hidden()
                    button.click()
                    dialog = page.locator("dialog.column-editor")
                    dialog.get_by_role("checkbox", name="NF dBm", exact=True).check()
                    dialog.get_by_role("button", name="적용", exact=True).click()
                    expect(dialog).not_to_be_attached()
                expect(noise).to_be_visible()
                assert "obs-radios" in devices.profiles.display_preferences()["columns"]
                assert not devices.monitor.requests, "column editing triggered device access"
            finally:
                context.close()


def check_new_defaults(browser):
    page = browser.new_page()
    try:
        page.set_content('<body data-host="service"></body>')
        page.add_script_tag(path=Path(__file__).resolve().parents[1] / "awqm/static/diagnostic-dom.js")
        defaults = {
            "obs-wlc": (10, [6, 7]), "obs-ap": (9, [2, 4]),
            "obs-ssids": (9, [5, 7]), "obs-client": (15, [4, 5, 6, 9]),
            "obs-radios": (14, []),
        }
        for key, (count, visible) in defaults.items():
            data = page.evaluate("""args => {
              const [key, count] = args, dom = AwqmDiagnosticDom;
              const names = Array.from({length:count}, (_,i)=>"column "+i);
              const wrap = dom.table(names, [names], key);
              document.body.append(wrap);
              return [...wrap.querySelectorAll("th")].map(n=>n.hidden);
            }""", [key, count])
            assert len(data) == count and all(not data[i] for i in visible), (key, data)
            if key == "obs-radios":
                assert data[6], "default NF column became visible"
    finally:
        page.close()


def check_scopes(browser):
    """Exercise the actual DOM builder in two synthetic scopes on one origin."""
    context = browser.new_context(viewport={"width": 911, "height": 512})
    try:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.route("https://ui.invalid/**", lambda route: route.fulfill(
            content_type="text/html", body='<body data-host="service"></body>'))
        assets = Path(__file__).resolve().parents[1] / "awqm" / "static"

        def mount(scope):
            page.goto("https://ui.invalid/")
            page.evaluate("v => document.body.dataset.preferenceScope = v", scope * 64)
            page.add_script_tag(path=assets / "diagnostic-dom.js")
            page.add_style_tag(path=assets / "unified.css")
            page.evaluate("""() => {
                const {el,table} = window.AwqmDiagnosticDom;
                document.body.append(table(["AP", "모델", "관측 상태", "채널"],
                    [[el("button", "SYNTHETIC-SECRET-ID"), "X", "관측", 0]], "fixture"));
            }""")

        mount("a")
        columns = page.locator(".column-settings")
        dialog = page.locator("dialog.column-editor")
        columns.press("Enter")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("checkbox", name="AP", exact=True)).to_be_disabled()
        expect(dialog.get_by_role("checkbox", name="관측 상태", exact=True)).to_be_disabled()
        dialog.get_by_role("checkbox", name="모델", exact=True).press("Space")
        dialog.get_by_role("button", name="채널 위로", exact=True).press("Enter")
        dialog.get_by_role("button", name="적용", exact=True).press("Enter")
        expect(dialog).not_to_be_attached()
        expect(columns).to_be_focused()
        visible = page.locator("thead th:visible")
        expect(visible).to_have_text(["AP", "채널", "관측 상태"])
        expect(page.locator("tbody td:visible")).to_have_text(["SYNTHETIC-SECRET-ID", "0", "관측"])
        assert "SYNTHETIC" not in page.evaluate("JSON.stringify(localStorage)")
        # A device refresh reuses the header but replaces the body in source order.
        page.evaluate("""() => {
          const t = document.querySelector("table");
          t.tBodies[0].replaceChildren();
          const row = t.tBodies[0].insertRow();
          for (const value of ["ID2", "X2", "대기", "36"]) row.insertCell().textContent = value;
          AwqmDiagnosticDom.configureTable(t, "fixture");
        }""")
        expect(columns).to_have_count(1)
        expect(page.locator("tbody td:visible")).to_have_text(["ID2", "36", "대기"])
        mount("b")
        expect(visible).to_have_text(["AP", "모델", "관측 상태", "채널"])
        mount("a")
        expect(visible).to_have_text(["AP", "채널", "관측 상태"])
        columns.click()
        page.keyboard.press("Escape")
        expect(columns).to_be_focused()
        page.evaluate("AwqmDiagnosticDom.resetColumns()")
        expect(visible).to_have_count(4)
        page.evaluate("""() => AwqmDiagnosticDom.setColumnStore({
            fixture: {version: 0, order: ["old"], hidden: ["old"]}}, async () => {})""")
        expect(visible).to_have_count(4)
        page.evaluate("""() => AwqmDiagnosticDom.setColumnStore({
            fixture: {version: 1, order: ["x", "x", "undefined"], hidden: ["x"]}}, async () => {})""")
        expect(visible).to_have_count(4)
        columns.click()
        page.evaluate("AwqmDiagnosticDom.clearColumnSession()")
        expect(dialog).not_to_be_attached()
    finally:
        context.close()


def verify():
    with ExitStack() as resources:
        root = Path(resources.enter_context(tempfile.TemporaryDirectory())).resolve()
        source = root / "records"
        source.mkdir()
        view = fixture(source)
        url, token, devices = resources.enter_context(server(root / "desktop"))
        resources.enter_context(patch.object(devices.operations.diagnostics, "view", return_value=view))
        playwright = resources.enter_context(sync_playwright())
        browser = playwright.chromium.launch()
        resources.callback(browser.close)
        check_observations(browser, url + "#settings=" + token)
        check_new_defaults(browser)
        check_scopes(browser)
        check_desktop_profile(browser, root / "relaunch", view)
        check_desktop(browser, root / "live", view)
        check_service_storage(browser)
        assert not devices.monitor.requests, "observation tabs triggered device access"
        return {"browser": browser.version, "tabs": 6, "device_connections": 0, "late_reply_rejected": True,
                "desktop_profile_relaunch": True,
                "columns": "keyboard, reorder, reset, session, scope isolation, migration"}


if __name__ == "__main__":
    print(json.dumps(verify()))
