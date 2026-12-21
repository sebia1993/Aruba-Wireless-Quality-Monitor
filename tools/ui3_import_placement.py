"""AWQM-IMPORT-01: count actual entries, including hidden DOM copies."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server
from tools.ui3_incident_rf_filters import sample_view, service_fixture
from tools.browser_validation import fixture_spki, login
from tools.ui3_routes import open_settings_category

ENTRY = "[data-open-offline-analysis]"


def count(page, surface, expected):
    expect(page.locator(".workspace-heading " + ENTRY)).to_have_count(0)
    expect(page.locator(ENTRY)).to_have_count(expected)
    if expected:
        expect(page.get_by_role("button", name="수집 데이터 불러오기", exact=True)).to_have_count(1)
        expect(page.locator("#content " + ENTRY)).to_be_visible()
    print(f"{surface}: {expected}", flush=True)


def wait_view(page, view):
    expect(page.locator("body")).to_have_attribute("data-screen", view)


def desktop(browser, url, token, devices):
    page = browser.new_page(viewport={"width": 390, "height": 844})
    try:
        page.goto(url + "#settings=" + token)
        page.locator("#nav [data-view=settings]").click()
        tabs = page.get_by_role("tablist", name="환경 설정 분류")
        def tab(key):
            button = tabs.locator(f'[data-settings-tab="{key}"]')
            button.click()
            expect(button).to_have_attribute("aria-selected", "true")
        expect(tabs.locator('[data-settings-tab="devices"]')).to_have_attribute("aria-selected", "true")
        count(page, "Desktop first connection", 0)
        devices.dispatch({"action": "configure", "username": "fixture", "password": "fixture-only",
                          "remember": False, "hosts": ["192.0.2.1"]})
        page.reload()
        page.locator("#nav [data-view=settings]").click()
        tab("devices")
        count(page, "Desktop devices and accounts", 0)
        tab("collection")
        count(page, "Desktop collection and alerts", 0)
        for _ in range(25):
            page.keyboard.press("Tab")
            assert not page.evaluate("document.activeElement.matches('[data-open-offline-analysis]')")
        tab("data")
        count(page, "Desktop data management", 1)
        target = page.locator("#content " + ENTRY)
        target.click()
        expect(page.get_by_role("dialog", name="오프라인 분석 모드")).to_be_visible()
        page.keyboard.press("Escape")
        expect(target).to_be_focused()
        page.reload()
        expect(tabs.locator('[data-settings-tab="data"]')).to_have_attribute("aria-selected", "true")
        count(page, "Desktop data management after reload", 1)
        page.locator("#nav [data-view=overview]").click()
        wait_view(page, "overview")
        count(page, "Desktop overview", 0)
        page.go_back()
        expect(tabs.locator('[data-settings-tab="data"]')).to_have_attribute("aria-selected", "true")
        count(page, "Desktop data management after back", 1)
        page.go_forward()
        wait_view(page, "overview")
        count(page, "Desktop overview after forward", 0)
        page.locator("#nav [data-view=observations]").click()
        wait_view(page, "observations")
        count(page, "Desktop quality and incidents", 0)
        page.locator("#quality-incidents").click()
        wait_view(page, "incidents")
        count(page, "Desktop incident management", 0)
        page.locator("#nav [data-view=overview]").click()
        page.locator("#noc-mode").click()
        wait_view(page, "noc")
        count(page, "Desktop NOC", 0)
        page.locator("#noc-detail-mode").click()
        count(page, "Desktop detailed NOC", 0)
        page.locator("#noc-mode").click()
        wait_view(page, "overview")
        count(page, "Desktop after NOC return", 0)
        page.goto(url + "?kiosk=1#settings=" + token)
        wait_view(page, "noc")
        expect(page.locator("body")).to_have_attribute("data-kiosk", "true")
        count(page, "Desktop kiosk startup", 0)
        assert not devices.monitor.requests
    finally:
        page.close()


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        launch = {"executable_path": os.environ.get("AWQM_TEST_CHROMIUM")}
        with server(root / "desktop") as (url, token, devices):
            with pw.chromium.launch(**launch) as browser:
                desktop(browser, url, token, devices)
        with service_fixture(root / "service", sample_view(root / "service-data")) as (url, cert):
            with pw.chromium.launch(**launch, args=["--ignore-certificate-errors-spki-list=" + fixture_spki(cert)]) as browser:
                for role in ("operator", "admin"):
                    page = browser.new_page()
                    try:
                        login(page, url, role)
                        count(page, f"HTTPS Service {role} overview", 0)
                        open_settings_category(page, "데이터 관리")
                        count(page, f"HTTPS Service {role} data management", 0)
                    finally:
                        page.close()


if __name__ == "__main__":
    main()
