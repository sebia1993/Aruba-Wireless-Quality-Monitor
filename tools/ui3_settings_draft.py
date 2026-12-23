"""Exercise local settings drafts in actual Chromium without reaching any WLC."""
from tempfile import TemporaryDirectory
import os

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.ui3_routes import expand_ap_secondary, open_settings_category


def verify(browser):
    with TemporaryDirectory() as root, server(root) as (base, token, devices):
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        def notice_response(response):
            if not response.url.endswith("/api/desktop/devices") or response.request.method != "POST":
                return False
            return response.request.post_data_json.get("action") == "dashboard_release_notice"
        with page.expect_response(notice_response) as fresh:
            page.goto(base + "#settings=" + token)
        assert fresh.value.json()["changes"] == []
        notice = page.get_by_role("region", name="업데이트 변경사항")
        expect(notice).to_have_count(0)
        with devices.profiles._database() as db:
            db.execute("UPDATE dashboard_versions SET version='0.1.0' WHERE scope='desktop'")
        page.reload()
        expect(notice.locator("li")).to_have_count(3)
        notice.get_by_role("button", name="확인").click()
        expect(notice).to_have_count(0)
        page.reload()
        open_settings_category(page, "장비 관리")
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
        confirmations = []
        def confirm_save(dialog):
            confirmations.append(dialog.message)
            dialog.accept()
        page.once("dialog", confirm_save)
        bar.get_by_role("button", name="저장", exact=True).click()
        expect(bar).to_be_hidden()
        assert len(confirmations) == 1 and "추가 1대" in confirmations[0] and "저장할까요?" in confirmations[0]
        assert all(value not in confirmations[0] for value in ("192.0.2.41", "fixture", "fixture-only-password"))
        expect(hosts).to_have_value("192.0.2.41")
        assert not devices.monitor.requests, "Saving alone must not start WLC collection"

        page.locator("[data-settings-tab=collection]").click()
        interval = page.locator("#interval")
        expect(interval).to_have_value("60")
        for seconds in (300, 120, 60):
            preset = page.locator(f"[data-poll-seconds='{seconds}']")
            preset.click()
            expect(interval).to_have_value(str(seconds))
            expect(preset).to_have_attribute("aria-pressed", "true")
            blocked = []
            def hold_cadence_requests(route):
                request = route.request
                if request.method == "POST":
                    action = request.post_data_json.get("action")
                    if action == "interval" or (blocked and action == "read" and len(blocked) == 1):
                        blocked.append(route)
                        return
                route.continue_()
            endpoint = "**/api/desktop/devices"
            page.route(endpoint, hold_cadence_requests)
            try:
                with page.expect_request(lambda request: request.url.endswith("/api/desktop/devices")
                        and request.method == "POST" and request.post_data_json.get("action") == "interval"):
                    page.locator("#save-interval").click()
                expect(interval).to_be_disabled()
                expect(page.locator("[data-poll-seconds='120']")).to_be_disabled()
                with page.expect_request(lambda request: request.url.endswith("/api/desktop/devices")
                        and request.method == "POST" and request.post_data_json.get("action") == "read"):
                    blocked[0].continue_()
                expect(interval).to_be_disabled()
                expect(page.locator("[data-poll-seconds='120']")).to_be_disabled()
                assert devices.profiles.poll_interval() == seconds
                blocked[1].continue_()
                expect(interval).to_be_editable()
                expect(page.locator("#local-period-preview")).to_have_text(f"현재 저장값: {seconds}초")
                expect(page.locator("#save-interval")).to_be_disabled()
            finally:
                page.unroute(endpoint, hold_cadence_requests)
        assert devices.profiles.poll_interval() == 60
        assert not devices.monitor.requests
        expect(notice).to_have_count(0)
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
        open_settings_category(page, "모니터링")
        expect(interval).to_have_value("62")
        expect(page.locator("#alerts-enabled")).to_be_checked()
        def open_retention():
            open_settings_category(page, "데이터 관리")
            details=page.locator("#settings-storage-details")
            if details.count() and not details.evaluate("node=>node.open"):
                details.locator(":scope > summary").click()

        open_retention()
        days = page.get_by_role("group", name="로컬 Radio 원시 이력 보관 기간", exact=True)
        save_days = page.get_by_role("button", name="보관 기간 저장", exact=True)
        default_days = days.get_by_role("button", name="기존 정책 유지", exact=True)
        expect(default_days).to_have_attribute("aria-pressed", "true")
        expect(save_days).to_be_disabled()
        assert devices.raw_history_choice.get() is None
        for choice in (7, 14, 30, None):
            previous = devices.raw_history_choice.get()
            selected = days.get_by_role("button", name=f"{choice}일", exact=True) if choice else default_days
            selected.click()
            expect(selected).to_have_attribute("aria-pressed", "true")
            assert devices.raw_history_choice.get() == previous
            with page.expect_response(lambda response:
                    response.url.endswith("/api/desktop/devices") and response.request.method == "POST"
                    and response.request.post_data_json.get("action") == "raw_history_days") as saved:
                save_days.click()
            assert saved.value.ok and devices.raw_history_choice.get() == choice
            page.reload()
            open_retention()
            expect(selected).to_have_attribute("aria-pressed", "true")
            expect(save_days).to_be_disabled()
        assert not devices.monitor.requests
        page.locator("#nav [data-view=observations]").click()
        expand_ap_secondary(page)
        page.locator('#ap-client-mode').click()
        expect(page.locator("#obs-hub")).to_contain_text("단말 로밍 이력 미측정")
        expect(page.locator("#obs-hub")).to_contain_text("관리자 인증")
        assert not devices.monitor.requests
        page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        with playwright.chromium.launch(executable_path=os.environ.get('AWQM_TEST_CHROMIUM')) as browser:
            verify(browser)
    print("Settings draft Chromium: PASS (dirty/revert/cancel/navigation/save-only/zero WLC connections)")
