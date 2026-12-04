"""Exercise the unified desktop HTTP shell at physical Windows display sizes using synthetic stores."""
import argparse
import base64
import math
import struct
import json
import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from tools.browser_navigation import open_view
from tools.board_visual_validation import check_board_visuals
from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture
from tools.four_screen_validation import check_incident_workbench, check_observation_scope_change
from tools.observation_console_validation import check_channel_capture, check_observation_console


def scope_request(route):
    return (route.request.method == "POST"
            and route.request.url.endswith("/api/desktop/analysis")
            and route.request.post_data_json["source"].startswith("/api/operations/overview"))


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
        expect(page.locator("#content .ui-kpi")).to_have_count(5)
        expect(page.locator("#content .ui-kpi").nth(2)).to_contain_text("102")
        expect(page.locator('#global-wlc-options option[value="WLC-1"]')).to_have_count(1)
        expect(page.locator(".history-chart svg")).to_be_visible()
        page.keyboard.press("Tab")
        expect(page.get_by_text("본문으로 이동", exact=True)).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#workspace")).to_be_focused()
        expect(page.locator("#nav button")).to_have_text(["종합 현황", "실시간 관측", "NOC 상황판", "장애 분석"])
        for view in ("overview", "noc", "radios", "clients", "rf", "workbench", "history", "observations", "settings", "operations"):
            menu = open_view(page, view)
            expect(menu).to_have_attribute("aria-current", "page")
            if view in ("overview", "noc", "rf"):
                expect(page.locator("#content .ui-kpi")).to_have_count(5)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (view, width, scale)
            if view in ("overview", "noc"):
                if view == "noc":
                    page.get_by_role("button", name="전체 화면", exact=True).click()
                    expect(page.get_by_role("button", name="전체 화면 종료", exact=True)).to_be_visible()
                # Capture the fractional CSS edge at the requested physical dimensions.
                bounds = {"x": 0, "y": 0, "width": width / scale, "height": height / scale, "scale": scale}
                screenshot = capture.send("Page.captureScreenshot", {"format": "png", "clip": bounds})
                pixels = base64.b64decode(screenshot["data"], validate=True)
                assert struct.unpack(">II", pixels[16:24]) == size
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
        expect(page.locator("#content .ui-kpi")).to_have_count(5)
        page.locator("#global-wlc").fill("MISSING")
        page.locator("#apply-scope").click()
        expect(page.locator("#content")).to_contain_text("이 범위에서 관측한 WLC가 없습니다.")
        page.locator("#reset-scope").click()
        expect(page.locator("#content .ui-kpi").nth(2)).to_contain_text("102")
        page.get_by_role("button", name="장애 근거", exact=True).first.click()
        drawer = page.locator("#detail")
        expect(drawer).to_be_visible()
        expect(drawer.get_by_text("근거 시점의 CLI 원문", exact=True)).to_be_visible()
        expect(drawer.get_by_role("button", name="이 시점의 원문 열기")).to_have_count(0)
        with page.expect_download() as downloaded:
            drawer.get_by_role("button", name="CSV 보고서", exact=True).click()
        assert downloaded.value.suggested_filename == "awqm-incident-report.csv"
        assert downloaded.value.failure() is None and Path(downloaded.value.path()).stat().st_size > 0
        page.keyboard.press("Escape")
        expect(drawer).to_be_hidden()
        page.locator("#theme-toggle").click()
        page.reload()
        expect(page.locator("#theme-toggle")).to_have_text("테마: 다크")
        saved = []
        def hold(route):
            if scope_request(route):
                saved.append(route)
            else:
                route.continue_()
        page.route("**/api/desktop/analysis", hold)
        page.locator("#refresh").click()
        expect(page.locator("#content")).to_have_attribute("aria-busy", "true")
        assert saved
        saved.pop().fulfill(status=403, content_type="application/json", body="{}")
        expect(page.locator("#content")).to_contain_text("권한 부족")
        page.locator("#refresh").click()
        expect(page.locator("#content")).to_have_attribute("aria-busy", "true")
        saved.pop().abort("internetdisconnected")
        expect(page.locator("#content")).to_contain_text("관측 조회 실패")
        page.unroute("**/api/desktop/analysis", hold)
        page.locator("#refresh").click()
        expect(page.locator("#content .ui-kpi")).to_have_count(5)
    finally:
        context.close()


def context_and_scope(browser, url, devices):
    hosts=["192.0.2.11","192.0.2.12"]
    devices.profiles.configure_shared("fixture", "fixture-only-password", False, hosts)
    context=browser.new_context(viewport={"width": 1366,"height": 768})
    try:
        page=context.new_page()
        page.goto(url)
        expect(page.locator("#content .history-chart")).to_be_visible()
        card=page.get_by_role("button",name="WLC-1 관측 조회",exact=True)
        card.focus()
        with page.expect_response(lambda response: scope_request(response)):
            page.locator("#refresh").evaluate("button => button.click()")
        expect(page.locator("#content")).to_have_attribute("aria-busy","false")
        expect(card).to_be_focused()
        with page.expect_response(lambda res: res.request.method == "POST"
                                  and res.url.endswith("/api/desktop/analysis")
                                  and res.request.post_data_json["source"] == "/api/operations/rf-trend?minutes=180") as trend:
            page.get_by_role("button", name="3시간", exact=True).click()
        assert trend.value.json()["resolution"] == "scope"
        expect(page.locator("#content .history-chart")).to_be_visible()
        page.evaluate("window.scrollTo(0,900)")
        original=page.evaluate("window.scrollY")
        assert original>300
        open_view(page, "noc")
        expect(page.get_by_role("button",name="3시간",exact=True)).to_have_attribute("aria-pressed","true")
        open_view(page, "overview")
        page.wait_for_function("y => Math.abs(window.scrollY-y)<=1",arg=original)
        page.locator("#global-wlc").fill("WLC-2")
        page.locator("#global-band").select_option("5GHz")
        page.locator("#apply-scope").click()
        expect(page.locator(".board-trend")).to_contain_text("WLC-2 · 5GHz · Radio 평균")
        expect(page.locator(".board-trend")).to_contain_text("이 기간에 저장된 RF 지표가 없습니다.")
        page.locator("#scope-ssid").click()
        expect(page.locator("#table")).to_have_value("SSID / BSSID")
        expect(page.locator("#observed-slot")).to_have_value("WLC-2")
        expect(page.locator('#band-choices [data-band="5GHz"]')).to_have_attribute("aria-pressed","true")
        devices.profiles.configure_shared("fixture", "fixture-only-password", False, hosts[:1])
        expect(page.locator("#observations")).to_be_hidden(timeout=10000)
        expect(page.locator("#scope-note")).to_contain_text("사라졌습니다")
        page.locator("#global-wlc").fill("WLC-2")
        page.locator("#apply-scope").click()
        page.locator("#scope-ssid").click()
        expect(page.locator("#scope-note")).to_contain_text("범위에 없습니다.")
        expect(page.locator("#observations")).to_be_hidden()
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
        browser = playwright.chromium.launch()
        resources.callback(browser.close)
        url += "#settings=" + token
        context = browser.new_context()
        page = context.new_page()
        page.goto(url)
        expect(page.locator("#content")).to_contain_text("이 범위에서 관측한 WLC가 없습니다.")
        expect(page.locator("#content .ui-kpi").nth(2)).to_contain_text("미측정")
        page.get_by_role("button", name="장비 등록", exact=True).click()
        expect(page.locator("#settings")).to_be_visible()
        expect(page.locator("#username")).to_be_focused()
        open_view(page, "overview")
        page.locator("#interest-open").click()
        page.get_by_role("button", name="이 PC의 저장 목록 불러오기", exact=True).click()
        expect(page.locator("#notice")).to_contain_text("계정에 저장된 관심 대상이 없습니다.")
        context.close()
        # Use the existing SQLite-backed acceptance fixture through the real desktop HTTP
        # transport. The fixture seam belongs only to this test process.
        resources.enter_context(patch.object(devices.operations.diagnostics, "view", return_value=view))
        results = [check_layout(browser, url, output, size, scale, theme)
                   for size in ((1366, 768), (1920, 1080))
                   for scale in (1.25, 1.5) for theme in ("light", "dark")]
        workbench = check_incident_workbench(browser, url, output)
        context = browser.new_context(accept_downloads=True, viewport={"width":1366,"height":768}, color_scheme="dark")
        try:
            board_page = context.new_page()
            board_page.goto(url)
            check_board_visuals(board_page, output)
            board_page.close()
            observation_page = context.new_page()
            observation_page.goto(url)
            check_observation_console(observation_page, output, "desktop")
        finally:
            context.close()
        check_observation_scope_change(browser, url, devices)
        states_and_exports(browser, url)
        context_and_scope(browser, url, devices)
        original_clock = view.clock
        with patch.object(view, "clock", lambda: original_clock() + 90):
            context = browser.new_context()
            page = context.new_page()
            page.goto(url)
            expect(page.locator("#notice")).to_contain_text("최근 관측 확인 불가")
            expect(page.locator(".board-trend .history-chart svg")).to_be_visible()
            context.close()
        assert not devices.monitor.requests, "viewing triggered device access"
        channel_capture = check_channel_capture(browser, output)
        result = {"displays": results, "browser": browser.version, "device_connections": 0, "incident_workbench": workbench,
                  "empty_stale_denied_offline_pending_retry": "pass", "keyboard": "pass", "controller_band_and_scroll_context": "pass",
                  "authenticated_desktop_csv": "pass", "evidence_not_retained": "pass", "channel_capture": channel_capture}
        (output / "browser.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(verify(parser.parse_args().output), ensure_ascii=False))
