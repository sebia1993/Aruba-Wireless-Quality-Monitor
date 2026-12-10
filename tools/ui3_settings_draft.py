"""Exercise local settings drafts in actual Chromium without reaching any WLC."""
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server


def verify(browser):
    with TemporaryDirectory() as root, server(root) as (base, token, devices):
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.goto(base + "#settings=" + token)
        page.locator("#device-nav [data-view=settings]").click()
        page.locator("#wizard-manual").click()
        bar = page.locator("#settings-draft-actions")
        hosts = page.locator("#hosts")
        expect(hosts).to_be_editable(timeout=4000)
        expect(bar).to_be_hidden()
        hosts.fill("192.0.2.41")
        expect(bar).to_be_visible(timeout=2000)
        hosts.fill("")
        expect(bar).to_be_hidden()
        hosts.fill("192.0.2.41")
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator("[data-view=overview]").first.click()
        expect(hosts).to_have_value("192.0.2.41")
        expect(bar).to_be_visible()
        bar.get_by_role("button", name="되돌리기", exact=True).click()
        expect(hosts).to_have_value("")
        expect(bar).to_be_hidden()
        assert not devices.monitor.requests

        page.locator("#username").fill("fixture")
        page.locator("#password").fill("fixture-only-password")
        hosts.fill("192.0.2.41")
        bar.get_by_role("button", name="저장", exact=True).click()
        expect(bar).to_be_hidden()
        expect(hosts).to_have_value("192.0.2.41")
        assert not devices.monitor.requests, "Saving alone must not start WLC collection"

        page.locator("[data-settings-tab=collection]").click()
        interval = page.locator("#interval")
        expect(interval).to_have_value("60")
        interval.fill("61")
        expect(bar).to_be_visible()
        bar.get_by_role("button", name="되돌리기", exact=True).click()
        expect(interval).to_have_value("60")
        expect(bar).to_be_hidden()
        interval.fill("61")
        page.locator("#alerts-enabled").check()
        expect(bar).to_be_visible()
        bar.get_by_role("button", name="저장", exact=True).click()
        expect(bar).to_be_hidden()
        expect(interval).to_have_value("61")
        expect(page.locator("#alerts-enabled")).to_be_checked()
        assert not devices.monitor.requests

        # If the second write fails, preserve its draft without rolling back the
        # first confirmed save, claiming both saved, or repeating the first POST.
        interval.fill("62")
        page.locator("#alerts-enabled").uncheck()
        mutations = []
        def fail_alert_save(route):
            request = route.request
            if request.method == "POST":
                action = request.post_data_json.get("action")
                if action not in {"read", "search"}:
                    mutations.append(action)
                if action == "alerts":
                    route.fulfill(status=500, json={"error": "시험 저장 실패"})
                    return
            route.continue_()
        page.route("**/api/desktop/devices", fail_alert_save)
        bar.get_by_role("button", name="저장", exact=True).click()
        expect(page.locator("#notice")).to_contain_text("시험 저장 실패")
        expect(bar).to_be_visible()
        expect(interval).to_have_value("62")
        expect(page.locator("#alerts-enabled")).not_to_be_checked()
        assert mutations == ["interval", "alerts"]
        assert devices.profiles.poll_interval() == 62
        assert devices.profiles.alerts_enabled() is True
        bar.get_by_role("button", name="되돌리기", exact=True).click()
        expect(bar).to_be_hidden()
        expect(page.locator("#alerts-enabled")).to_be_checked()
        assert mutations == ["interval", "alerts"]
        assert not devices.monitor.requests
        page.reload()
        page.locator("#device-nav [data-view=settings]").click()
        page.locator("[data-settings-tab=collection]").click()
        expect(interval).to_have_value("62")
        expect(page.locator("#alerts-enabled")).to_be_checked()
        page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        with playwright.chromium.launch() as browser:
            verify(browser)
    print("Settings draft Chromium: PASS (dirty/revert/cancel/navigation/save-only/zero WLC connections)")
