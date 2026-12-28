"""Exercise the unified desktop HTTP shell at physical Windows display sizes using synthetic stores."""
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode, open_interest
from tools.ui3_routes import open_secondary, open_settings_category, expand_incident_tools
import argparse
import base64
import math
import os
import struct
import json
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture


def scope_request(route):
    return (route.request.method == "POST"
            and route.request.url.endswith("/api/desktop/analysis")
            and route.request.post_data_json["source"].startswith("/api/operations/overview"))


def overview_distribution(page, *, measured=True):
    board = page.locator("#content")
    panel = board.locator("#operator-overview-history")
    disclosure = panel.get_by_text("RF 이력·분포 보기",exact=True)
    titles = ["대역별 Radio 분포", "채널별 Radio 분포"]
    expect(disclosure).to_be_visible()
    expect(panel).not_to_have_attribute("open","")
    for title in titles:
        expect(board.get_by_role("heading",name=title,exact=True)).to_have_count(0)
    disclosure.press("Enter")
    expect(panel).to_have_attribute("open","")
    page.locator("#rf-tab-distribution").click()
    grid = panel.locator(".ui-panels")
    expect(grid.get_by_role("heading")).to_have_text(titles)
    if measured:
        expect(grid.locator('meter[aria-label="5GHz 관측 수"]')).to_have_attribute("value","102")
    disclosure.press("Enter")
    expect(panel).not_to_have_attribute("open","")
    expect(grid).to_have_count(0)


def check_layout(browser, url, output, size, scale, theme):
    width, height = size
    context = browser.new_context(viewport={"width": math.ceil(width / scale), "height": math.ceil(height / scale)},
                                  device_scale_factor=scale, color_scheme=theme)
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        capture=context.new_cdp_session(page)
        page.goto(url)
        expect(page.locator("#overview-priority .ui-kpi, #content .ui-kpi")).to_have_count(6)
        expect(page.locator("#content [data-focus-key=kpi-radios]")).to_contain_text("102")
        page.keyboard.press("Tab")
        expect(page.get_by_text("본문으로 이동", exact=True)).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#workspace")).to_be_focused()
        overview_distribution(page)
        page.wait_for_function("window.awqmDisplayPreferences !== undefined")
        for _ in range(3):
            if page.evaluate("document.documentElement.dataset.theme") == theme:
                break
            page.locator("#theme-toggle").click()
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        for removed in ("radios", "clients", "rf", "workbench", "history"):
            expect(page.locator(f'#nav [data-view="{removed}"]')).to_have_count(0)
        expect(page.locator("#nav button")).to_have_count(3)
        for view in ("overview", "noc", "observations", "incidents", "diagnostics", "settings", "operations"):
            if view == "noc":
                page.locator("#noc-mode").click()
            elif view == "operations":
                open_settings_category(page, "모니터링")
                expect(page.locator("#v15-collection-policy-panel")).to_be_visible()
            elif view in ("incidents","diagnostics"):
                open_secondary(page,view)
            else:
                page.locator('#nav [data-view="' + view + '"]').click()
            if view == "diagnostics":
                expect(page.locator("#diag-wlc-filter")).to_be_visible()
            if view == "settings":
                tabs = page.get_by_role("tablist", name="환경 설정 분류")
                expect(tabs.get_by_role("tab")).to_have_text(["장비 및 계정", "수집 주기", "감시 및 알림", "데이터 및 백업", "화면 표시"])
                expect(tabs.get_by_role("tab", name="장비 및 계정", exact=True)).to_have_attribute("aria-selected", "true")
            expect(page.locator("#nav button[aria-current=page]")).to_have_attribute("data-view", {"noc": "overview", "operations": "settings", "incidents": "observations", "diagnostics": "overview"}.get(view, view))
            if view == "overview":
                expect(page.locator("#overview-priority .ui-kpi, #content .ui-kpi")).to_have_count(6)
            if view == "noc":
                # Simplified fullscreen is the default; the five legacy KPI
                # cards and controls remain available in explicit detail mode.
                expect(page.locator("#content .operator-noc-signal")).to_be_visible()
                expect(page.locator("#content .ui-kpi")).to_have_count(0)
                assert page.locator("#content .operator-noc-card").count() <= 12
                expect(page.locator("#noc-detail-mode")).to_have_attribute("aria-pressed", "false")
                page.locator("#noc-detail-mode").click()
                expect(page.locator("#noc-detail-mode")).to_have_attribute("aria-pressed", "true")
                expect(page.locator("#content .ui-kpi")).to_have_count(5)
                expect(page.get_by_role("heading",name="대역별 Radio 분포",exact=True)).to_be_visible()
                expect(page.get_by_role("heading",name="채널별 Radio 분포",exact=True)).to_be_visible()
            if view == "observations":
                open_all_ap(page)
                expect(page.locator('table[data-column-schema="obs-ap"] tbody tr').first).to_be_visible()
                expect(page.locator('#obs-hub .ap-mode-actions [data-ap-subview]')).to_have_text(["AP 목록", "전체 Radio 비교", "SSID·BSSID 검색"])
            if view == "incidents":
                expect(page.locator("#incident-index")).to_contain_text("관련 기록")
                expect(page.locator('#incidents-hub .inc-tabs button[role="tab"]')).to_have_text([
                    "미종결 기록", "기간별 기록"])
                expect(page.locator('[data-inc-tab="current"]')).to_have_attribute("aria-selected", "true")
                expand_incident_tools(page)
                expect(page.locator('[data-inc-panel="focus"]')).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (view, width, scale)
            if view not in ("overview", "noc"):
                page.screenshot(path=output / f"{view}-{width}x{height}-{scale}-{theme}.png")
            if view in ("overview", "noc"):
                if view == "noc":
                    page.get_by_role("button", name="화면 갱신 일시 중지", exact=True).click()
                    page.get_by_role("button", name="화면 갱신 재개", exact=True).click()
                    expect(page.get_by_role("button", name="전체 화면 종료", exact=True)).to_be_visible()
                # Opening the distribution can scroll the document. The CDP clip
                # starts at the document origin, outside that scrolled viewport.
                page.evaluate("window.scrollTo({top:0,left:0,behavior:'instant'})")
                page.wait_for_function("window.scrollY === 0 && window.scrollX === 0")
                expect(page.locator("#content .ui-kpi").first).to_be_visible()
                page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
                # Capture the fractional CSS edge at the requested physical dimensions.
                bounds = {"x": 0, "y": 0, "width": width / scale, "height": height / scale, "scale": scale}
                screenshot = capture.send("Page.captureScreenshot", {"format": "png", "clip": bounds})
                pixels = base64.b64decode(screenshot["data"], validate=True)
                assert struct.unpack(">II", pixels[16:24]) == size
                # The KPI row may be below the fold at 150% zoom. Check the
                # actual PNG for a blank crop regardless of visible controls.
                assert page.evaluate("""async data => {
                    const bytes = Uint8Array.from(atob(data), c => c.charCodeAt(0));
                    const bitmap = await createImageBitmap(new Blob([bytes], {type: "image/png"}));
                    const canvas = new OffscreenCanvas(96, 54);
                    const ctx = canvas.getContext('2d');
                    ctx.drawImage(bitmap, 0, 0, 96, 54);
                    bitmap.close();
                    const colors = new Uint32Array(ctx.getImageData(0,0,96,54).data.buffer);
                    return new Set(colors).size > 16;
                }""", screenshot["data"]), ("blank capture", view, size, scale, theme)
                (output / f"{view}-{width}x{height}-{scale}-{theme}.png").write_bytes(pixels)
                if view == "noc":
                    page.get_by_role("button", name="전체 화면 종료", exact=True).click()
        assert not errors, errors
        return {"physical": list(size), "css_viewport": page.viewport_size, "scale": scale, "theme": theme}
    finally:
        context.close()


def states_and_exports(browser, url):
    context = browser.new_context(accept_downloads=True)
    try:
        page = context.new_page()
        page.goto(url)
        expect(page.locator("#overview-priority .ui-kpi, #content .ui-kpi")).to_have_count(6)
        for removed in ("apply-scope", "reset-scope", "scope-ssid"):
            expect(page.locator(f"#{removed}")).to_have_count(0)
        expect(page.locator("#global-wlc")).to_be_visible()
        page.locator("#global-wlc").select_option("WLC-1")
        expect(page.locator("#scope-summary")).to_contain_text("선택 WLC WLC-1")
        expect(page.locator("#clear-global-wlc")).to_be_visible()
        page.locator("#clear-global-wlc").click()
        expect(page.locator("#clear-global-wlc")).to_be_hidden()
        expect(page.locator("#content [data-focus-key=kpi-radios]")).to_contain_text("102")
        expect(page.locator("#overview-optional-details")).to_have_count(0)
        open_secondary(page, "incidents")
        page.get_by_role("tab", name="기간별 기록", exact=True).click()
        history = page.locator("#incidents-history-host")
        expect(history).to_be_hidden()
        def history_read(reply):
            request = reply.request
            if request.method == "GET":
                return "/api/incidents?" in reply.url
            return (request.method == "POST" and reply.url.endswith("/api/desktop/analysis")
                    and request.post_data_json.get("source","").startswith("/api/incidents?"))
        with page.expect_response(history_read) as captured:
            expand_incident_tools(page)
        assert captured.value.ok, "past RF evidence request failed"
        fixture_episode = history.get_by_role("button", name="DEMO-BROWSER-0102", exact=True)
        expect(fixture_episode).to_be_visible()
        fixture_episode.click()
        drawer = page.locator("#detail")
        expect(drawer).to_be_visible()
        drawer.get_by_role("button", name="장애 이력 상세", exact=True).click()
        page.locator("#expand-detail").click()
        expect(drawer).to_have_class("expanded")
        assert drawer.bounding_box()["width"] >= page.viewport_size["width"] - 1
        expect(drawer.get_by_text("근거 시점의 CLI 원문", exact=True)).to_be_visible()
        expect(drawer.get_by_role("button", name="이 시점의 원문 열기")).to_have_count(0)
        with page.expect_download() as downloaded:
            drawer.get_by_role("button", name="CSV 보고서", exact=True).click()
        assert downloaded.value.suggested_filename == "awqm-incident-report.csv"
        assert downloaded.value.failure() is None and Path(downloaded.value.path()).stat().st_size > 0
        page.keyboard.press("Escape")
        expect(drawer).to_be_hidden()
        page.locator('#nav [data-view="overview"]').click()
        expect(page.locator("#overview-priority .ui-kpi, #content .ui-kpi")).to_have_count(6)
        expected = "테마: 라이트" if page.locator("#theme-toggle").get_attribute("aria-checked") == "true" else "테마: 다크"
        with page.expect_response(lambda r: r.url.endswith("/api/desktop/devices") and
                                  r.request.post_data_json.get("action") == "set_display_preferences"):
            page.locator("#theme-toggle").click()
        page.reload()
        expect(page.locator("#theme-toggle")).to_have_text(expected)
        failures = iter(("forbidden", "offline"))
        def fail_overview(route):
            if not scope_request(route):
                route.continue_()
                return
            expect(page.locator("#content")).to_have_attribute("aria-busy", "true")
            if next(failures) == "forbidden":
                route.fulfill(status=403, content_type="application/json", body="{}")
            else:
                route.abort("internetdisconnected")
        page.route("**/api/desktop/analysis", fail_overview)
        page.evaluate("window.awqmRefreshOverview()")
        expect(page.locator("#content")).to_contain_text("권한 부족")
        page.evaluate("window.awqmRefreshOverview()")
        expect(page.locator("#content")).to_contain_text("관측 조회 실패")
        page.unroute("**/api/desktop/analysis", fail_overview)
        page.evaluate("window.awqmRefreshOverview()")
        expect(page.locator("#overview-priority .ui-kpi, #content .ui-kpi")).to_have_count(6)
    finally:
        context.close()


def context_and_scope(browser, url, devices):
    hosts=["192.0.2.11","192.0.2.12"]
    devices.profiles.configure_shared("fixture", "fixture-only-password", False, hosts)
    context=browser.new_context(viewport={"width": 1366,"height": 768})
    try:
        page=context.new_page()
        page.goto(url)
        overview_distribution(page)
        card=page.get_by_role("button",name="WLC-1 관측 조회",exact=True)
        card.focus()
        with page.expect_response(lambda response: scope_request(response)):
            page.evaluate("window.awqmRefreshOverview()")
        expect(page.locator("#content")).to_have_attribute("aria-busy","false")
        expect(card).to_be_focused()
        # The heading now scrolls away. A mouse click scrolls the page to
        # the button first. Use keyboard activation at the actual saved offset.
        page.locator("#noc-mode").focus()
        page.evaluate("window.scrollTo(0,900)")
        original=page.evaluate("window.scrollY")
        assert original>300
        page.keyboard.press("Enter")
        expect(page.locator("#content .operator-noc-signal")).to_be_visible()
        page.locator("#noc-detail-mode").click()
        expect(page.get_by_role("heading", name="대역별 Radio 분포", exact=True)).to_be_visible()
        page.locator('#noc-mode').click()
        page.wait_for_function("y => Math.abs(window.scrollY-y)<=1",arg=original)
        page.locator("#noc-mode").evaluate("b=>b.focus({preventScroll:true})")
        page.keyboard.press("Enter")
        page.locator("#noc-detail-mode").click()
        expect(page.get_by_role("heading", name="채널별 Radio 분포", exact=True)).to_be_visible()
        page.locator('#noc-mode').click()
        page.wait_for_function("y => Math.abs(window.scrollY-y)<=1",arg=original)
        page.locator("#global-wlc").select_option("WLC-2")
        expect(page.locator("#scope-summary")).to_contain_text("선택 WLC WLC-2")
        page.locator('#nav [data-view="observations"]').click()
        expect(page.locator('#ap-mode-ap')).to_have_attribute("aria-pressed", "true")
        expect(page.locator('#obs-hub-query')).to_be_visible()
        open_ap_mode(page, "ap")
        open_ap_mode(page, "ssids")
        page.locator("#global-wlc").select_option("WLC-2")
        page.locator("#obs-hub-band").select_option("5GHz")
        expect(page.locator("#global-wlc")).to_have_value("WLC-2")
        expect(page.locator("#obs-hub-band")).to_have_value("5GHz")
        expect(page.locator("#source-diagnostics-panel")).not_to_have_attribute("open", "")
        devices.profiles.configure_shared("fixture", "fixture-only-password", False, hosts[:1])
        expect(page.locator("#global-wlc")).to_have_value("", timeout=10000)
        expect(page.locator('#global-wlc option[value="WLC-2"]')).to_have_count(0)
    finally:
        context.close()


def verify(output):
    output.mkdir(parents=True, exist_ok=True)
    with ExitStack() as resources:
        root = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        source = root / "records"
        source.mkdir()
        view = fixture(source)
        url, token, devices = resources.enter_context(server(root / "desktop"))
        playwright = resources.enter_context(sync_playwright())
        browser = playwright.chromium.launch(executable_path=os.getenv("AWQM_VALIDATION_CHROMIUM"))
        resources.callback(browser.close)
        url += "#settings=" + token
        context = browser.new_context()
        page = context.new_page()
        page.goto(url)
        expect(page.locator("#content")).to_contain_text("이 범위에서 관측한 WLC가 없습니다.")
        expect(page.locator("#content [data-focus-key=kpi-radios]")).to_contain_text("미측정")
        open_interest(page)
        page.get_by_role("button", name="이 PC의 저장 목록 불러오기", exact=True).click()
        expect(page.locator("#notice")).to_contain_text("계정에 저장된 관심 대상이 없습니다.")
        context.close()
        # Use the existing SQLite-backed acceptance fixture through the real desktop HTTP
        # transport. The fixture seam belongs only to this test process.
        resources.enter_context(patch.object(devices.operations.diagnostics, "view", return_value=view))
        results = [check_layout(browser, url, output, size, scale, theme)
                   for size in ((1366, 768), (1920, 1080))
                   for scale in (1, 1.25, 1.5) for theme in ("light", "dark")]
        states_and_exports(browser, url)
        context_and_scope(browser, url, devices)
        original_clock = view.clock
        with patch.object(view, "clock", lambda: original_clock() + 90):
            context = browser.new_context()
            page = context.new_page()
            page.goto(url)
            expect(page.locator("#notice")).to_contain_text("수집 시작 전 · 마지막 Radio 측정")
            # A running collector with the identical expired publication
            # still reports the real delay, even with an older measurement.
            devices.monitor.states[devices.profiles.list()[0].id] = dict(
                running=True,connection="연결 성공",stale=True,observed_at=original_clock())
            page = context.new_page()
            page.goto(url)
            expect(page.locator("#header-collection-action")).to_have_text("일시정지")
            expect(page.locator("#notice")).to_contain_text("최근 관측 확인 불가")
            overview_distribution(page, measured=False)
            page.locator("#noc-mode").click()
            page.locator("#noc-detail-mode").click()
            expect(page.get_by_role("heading",name="대역별 Radio 분포",exact=True)).to_be_visible()
            expect(page.locator("#content")).to_contain_text("미측정")
            context.close()
        assert not devices.monitor.requests, "viewing triggered device access"
        result = {"displays": results, "browser": browser.version, "device_connections": 0,
                  "empty_stale_denied_offline_pending_retry": "pass", "keyboard": "pass", "controller_band_and_scroll_context": "pass",
                  "authenticated_desktop_csv": "pass", "evidence_not_retained": "pass"}
        (output / "browser.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(verify(parser.parse_args().output), ensure_ascii=False))
