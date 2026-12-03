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

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture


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
        expect(page.locator(".history-chart svg")).to_be_visible()
        page.keyboard.press("Tab")
        expect(page.get_by_text("본문으로 이동", exact=True)).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.locator("#workspace")).to_be_focused()
        for view in ("overview", "noc", "radios", "clients", "rf", "workbench", "history", "observations", "settings", "operations"):
            page.locator('#nav [data-view="' + view + '"]').click()
            expect(page.locator("#nav button[aria-current=page]")).to_have_attribute("data-view", view)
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
        states_and_exports(browser, url)
        original_clock = view.clock
        with patch.object(view, "clock", lambda: original_clock() + 90):
            context = browser.new_context()
            page = context.new_page()
            page.goto(url)
            expect(page.locator("#notice")).to_contain_text("최근 관측 확인 불가")
            expect(page.locator("#content")).to_contain_text("시계열을 연결할 수 있는 최근 Radio가 없습니다.")
            context.close()
        assert not devices.monitor.requests, "viewing triggered device access"
        result = {"displays": results, "browser": browser.version, "device_connections": 0,
                  "empty_stale_denied_offline_pending_retry": "pass", "keyboard": "pass",
                  "authenticated_desktop_csv": "pass", "evidence_not_retained": "pass"}
        (output / "browser.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(json.dumps(verify(parser.parse_args().output), ensure_ascii=False))
