"""Synthetic Chromium checks of UI 3 observation tabs, table preferences and expired scopes."""
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode, expand_ap_secondary, expand_ap_filters
from tools.ui3_routes import open_secondary
import json
import tempfile
from contextlib import ExitStack
from pathlib import Path
from time import monotonic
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
        tabs = page.locator("#obs-hub .ap-mode-actions [data-ap-subview]")
        expect(tabs).to_have_text(["AP 목록", "전체 Radio 비교", "SSID·BSSID 검색"])
        page.locator("#obs-radio-filter-details > summary").click()
        scope = page.locator("#global-wlc")
        scope.select_option("WLC-1")
        expect(page.locator("#global-wlc")).to_have_value("WLC-1")
        open_secondary(page, "diagnostics")
        expect(page.locator("#diag-wlc-filter")).to_have_value("WLC-1")
        page.locator("#diag-wlc-filter").select_option("")
        expect(page.locator("#global-wlc")).to_have_value("")
        page.locator('#nav [data-view="observations"]').click()
        expect(scope).to_have_value("")
        tools = page.locator("#ap-secondary-tools > summary")
        tools.focus()
        tools.press("Enter")
        compare = page.locator("#ap-compare-search > summary")
        compare.focus()
        expect(compare).to_be_focused()
        compare.press("Enter")
        compare.press("Tab")
        expect(tabs.nth(1)).to_be_focused()
        tabs.nth(1).press("Enter")
        radio = page.locator('#obs-hub table[data-column-schema="obs-radios"]')
        expect(radio.locator("tbody tr")).to_have_count(50)
        assert radio.locator("progress.radio-metric-bar").count() > 0, "missing measured Radio bars"
        expect(radio.locator("tbody .radio-reference-badge")).to_have_count(50)
        scroll_box = radio.locator("xpath=ancestor::div[contains(@class,'table-wrap')][1]")
        top = page.get_by_role("button", name="맨 위로")
        # At short heights keyboard navigation can scroll the document past
        # its own threshold before we exercise the independent table scroller.
        page.evaluate("document.scrollingElement.scrollTop = 0")
        page.wait_for_function("document.scrollingElement.scrollTop === 0")
        expect(top).to_be_hidden()
        scroll_box.evaluate("node => {node.scrollTop = 470;}")
        expect(top).to_be_visible()
        assert scroll_box.evaluate("""node => {
          const th = node.querySelector('th:not([hidden])');
          return getComputedStyle(th).position === 'sticky' &&
            getComputedStyle(th).zIndex === '5' &&
            Math.abs(th.getBoundingClientRect().top - node.getBoundingClientRect().top) <= 3;
        }"""), "Radio heading did not stick to its scroll container"
        top.click()
        expect(top).to_be_hidden()
        page.wait_for_function("node => node.scrollTop === 0", arg=scroll_box.element_handle())

        expect(radio.locator("thead th", has_text="NF dBm")).to_be_hidden()
        expect(radio.locator("thead th", has_text="관측 상태")).to_be_visible()
        expected = ["AP명","대역 / 채널","채널 사용률 (%)","간섭률 (%)","연결 단말 수","관측 상태"]
        expect(radio.locator("thead th:visible")).to_have_text(expected)
        page.set_viewport_size({"width":1366,"height":768})
        assert radio.locator("xpath=ancestor::div[contains(@class,'table-wrap')][1]").evaluate(
            "n => n.scrollWidth <= n.clientWidth + 1"), "default Radio columns overflow at 1366px"
        open_ap_mode(page, "ap")
        open_all_ap(page)
        physical=page.locator('table[data-column-schema="obs-ap"]')
        expect(physical.locator("thead th:visible")).to_have_text([
            "AP명","확인 사유·상태","AP 연결 단말 수"])
        assert physical.locator("xpath=ancestor::div[contains(@class,'table-wrap')][1]").evaluate(
            "n => n.scrollWidth <= n.clientWidth + 1"), "default AP columns overflow at 1366px"
        expect(page.locator(".obs-radio-count")).to_contain_text("선택 범위에서 식별된 AP")
        with page.expect_request(lambda request: request.url.endswith("/api/desktop/analysis")
                                 and "/api/observations/aps?" in request.post_data_json["source"]
                                 and "quick=attention" in request.post_data_json["source"]):
            expand_ap_filters(page)
            page.get_by_role("button",name="주의/위험만").click()
        filters=page.get_by_role("group",name="적용 중인 필터")
        expect(filters).to_contain_text("주의/위험만")
        expect(page.locator(".obs-radio-count")).not_to_contain_text("주의/위험만")
        filters.get_by_role("button",name="모두 초기화").click()
        expect(page.locator('[data-radio-quick=""]')).to_have_attribute("aria-pressed","true")
        open_ap_mode(page, "radios")

        expect(page.locator(".obs-radio-count")).to_contain_text("저장된 Radio")
        expand_ap_filters(page)
        page.locator('[data-operator-band="5GHz"]').click()
        expect(page.locator("#obs-hub-band")).to_have_value("5GHz")
        with page.expect_request(lambda request: request.url.endswith("/api/desktop/analysis")
                                 and "quick=high_utilization" in request.post_data_json["source"]) as req:
            expand_ap_filters(page)
            page.get_by_role("button",name="사용률 75%↑").click()
        assert "band=5GHz" in req.value.post_data_json["source"]
        expect(page.locator(".obs-radio-count")).to_contain_text("사용률 75%↑")
        page.locator(".obs-radio-count").get_by_role("button",name="모든 필터 해제").click()
        expect(page.locator('[data-operator-band=""]')).to_have_attribute("aria-pressed","true")
        expect(page.locator('[data-radio-quick=""]')).to_have_attribute("aria-pressed","true")
        query = page.locator("#obs-hub-query")
        query.fill("NO-SUCH-AWQM-AP")
        expect(page.locator(".obs-radio-count")).to_contain_text("조건 일치 0개")
        expect(page.locator(".obs-radio-count").get_by_role("button",name="모든 필터 해제")).to_be_visible()
        query.fill("DEMO-BROWSER-0001")
        query.press("Enter")
        expect(radio.locator("tbody tr")).to_have_count(1)
        open_ap_mode(page, "ssids")
        expect(query).to_have_value("")
        expect(page.locator("#obs-hub-band option")).to_have_text(["전체", "2.4 GHz", "5 GHz", "6 GHz", "미확인"])
        expect(page.locator("#obs-hub-ssid")).to_be_attached()
        expand_ap_secondary(page)
        page.locator("#ap-client-mode").click()
        expect(page.locator(".obs-client-scope")).to_be_visible()
        page.locator("#ap-client-mode").click()
        open_ap_mode(page, "radios")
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
                # Finish the initial AP render before switching tables. Hold only
                # the display profile, so a late AP response cannot move the
                # comparison controls during the keyboard/mouse interaction.
                body = page.locator("#obs-hub .obs-hub-body")
                expect(body).to_have_attribute("aria-busy", "false")
                # This POST loads the rows, independently of the display
                # preferences deliberately held on first launch. Check both.
                def is_radio_page(response):
                    req = response.request
                    return (req.method == "POST" and response.url.endswith("/api/desktop/analysis")
                            and req.post_data_json.get("source", "").startswith("/api/radios?"))

                started = monotonic()
                with page.expect_response(is_radio_page, timeout=10000) as pending:
                    open_ap_mode(page, "radios")
                response = pending.value
                received = monotonic()
                assert response.status == 200, response.status
                expect(page.locator("#ap-mode-radios")).to_have_attribute("aria-pressed", "true")
                expect(body).to_have_attribute("aria-busy", "false")
                button = page.locator('.column-settings[data-schema="obs-radios"]')
                noise = page.locator('table[data-column-schema="obs-radios"] th', has_text="NF dBm")
                expect(noise).to_be_attached()
                print(f"Radio table first={first} response {received-started:.3f}s, column confirmed {monotonic()-received:.3f}s later")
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
            "obs-wlc": (10, [6, 7]), "obs-ap": (11, [0, 1, 2]),
            "obs-ssids": (9, [5, 7]), "obs-client": (15, [4, 5, 6, 9]),
            "obs-radios": (14, [0, 2, 4, 5, 7, 8]),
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
            if key in ("obs-radios","obs-ap"):
                assert [i for i, hidden in enumerate(data) if not hidden] == visible, (key, data)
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
            page.evaluate("""v => {
                document.body.dataset.preferenceScope = v;
                // The transport is deliberately synthetic here; real Service
                // login and expiry are exercised by the session browser test.
                window.awqmCheckSession = async () => true;
            }""", scope * 64)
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
