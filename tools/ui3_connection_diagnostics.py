"""Actual loopback Chromium tests for the existing WLC probe's evidence boundaries."""
from tempfile import TemporaryDirectory
from tools.ui3_routes import open_settings_category, open_device_control

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server


def verify(browser):
    with TemporaryDirectory() as root, server(root) as (base, token, devices):
        devices.profiles.configure_shared("fixture", "fixture-only-password", False,
                                         [f"192.0.2.{i}" for i in range(11, 18)])
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.goto(base + "devices#settings=" + token)
        rows = page.locator("#wlc-connection-checks li")

        def check(wlc, expected):
            page.locator("#slot").select_option(wlc)
            open_device_control(page, wlc)
            page.locator("#retry").click()
            page.wait_for_function("() => !busy && !snapshot.testing")
            open_settings_category(page, "장비 및 계정")
            expect(rows).to_have_count(3, timeout=2500)
            for n, code in enumerate(expected):
                expect(rows.nth(n)).to_have_attribute("data-state", code)

        check("WLC-1", ["passed", "passed", "passed"])
        expect(rows.nth(2)).to_contain_text("AP 정보는 이 시험에서 조회하지 않음")
        assert devices.monitor.requests == [("WLC-1", True)]
        check("WLC-6", ["passed", "passed", "failed"])
        expect(rows.nth(2)).to_contain_text("조회 권한")
        check("WLC-7", ["passed", "passed", "unknown"])
        assert all(probe for _, probe in devices.monitor.requests)
        assert not any(state["running"] for state in devices.monitor.states.values())
        page.close()

    with TemporaryDirectory() as root, server(root) as (base, token, devices):
        devices.profiles.configure_shared("fixture", "wrong-fixture-password", False, ["192.0.2.1"])
        page = browser.new_page()
        page.goto(base + "devices#settings=" + token)
        open_device_control(page, "WLC-1")
        page.locator("#retry").click()
        page.wait_for_function("() => !busy && !snapshot.testing")
        open_settings_category(page, "장비 및 계정")
        rows = page.locator("#wlc-connection-checks li")
        expect(rows.nth(0)).to_have_attribute("data-state", "passed")
        expect(rows.nth(1)).to_have_attribute("data-state", "failed")
        expect(rows.nth(2)).to_have_attribute("data-state", "waiting")
        assert devices.monitor.requests == [("WLC-1", True)]
        page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        verify(browser)
    print("Connection diagnostics Chromium: PASS (confirmed SSH, denied read, unknown CLI, rejected auth; probe only)")
