"""Exercise first WLC setup with locally generated fixture responses only."""
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server


def verify(browser):
    for password, approved in [("wrong-fixture-password", False), ("fixture-only-password", True)]:
        with TemporaryDirectory() as root, server(root) as (base, token, devices):
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.goto(base + "#settings=" + token)
            page.locator("#device-nav [data-view=settings]").click()
            wizard = page.locator("#first-controller-wizard")
            expect(wizard).to_be_visible(timeout=4000)
            expect(wizard).to_have_attribute("data-step", "1")
            expect(page.locator("#username")).to_be_hidden()
            expect(page.locator("#wizard-next")).to_be_disabled()
            page.locator("#hosts").fill("192.0.2.41")
            page.locator("#wizard-next").click()
            expect(wizard).to_have_attribute("data-step", "2")
            expect(page.locator("#username")).to_be_visible()
            assert not devices.monitor.requests
            page.locator("#username").fill("fixture")
            page.locator("#password").fill(password)
            page.once("dialog",lambda dialog: dialog.accept())
            page.locator("#wizard-test").click()
            expected = "passed" if approved else "failed"
            expect(page.locator("#wlc-connection-stages li").nth(1)).to_have_attribute("data-state", expected)
            assert devices.monitor.requests == [("WLC-1", True)]
            assert not any(state["running"] for state in devices.monitor.states.values())
            expect(page.locator("#password")).to_have_value("")
            if approved:
                checklist=page.locator("#wlc-connection-stages li")
                expect(checklist).to_have_count(7)
                expect(checklist.nth(3)).to_contain_text("권한 거부")
                expect(checklist.nth(4)).to_contain_text("조회 성공")
                expect(checklist.nth(5)).to_contain_text("조회 성공")
                expect(checklist.nth(6)).to_contain_text("조회 권한 부족")
                expect(wizard).to_have_attribute("data-step", "3")
                page.locator("#wizard-start").click()
                expect(page.locator("#heading")).to_have_text("종합 현황")
                expect(wizard).to_be_hidden()
                assert devices.monitor.requests == [("WLC-1", True), ("WLC-1", False)]
            else:
                expect(wizard).to_have_attribute("data-step", "2")
                expect(page.locator("#wizard-start")).to_be_hidden()
                expect(page.locator("#wizard-start")).to_be_disabled()
            page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        verify(browser)
    print("First controller Chromium: PASS (no implicit login/start, probe separated from explicit collection)")
