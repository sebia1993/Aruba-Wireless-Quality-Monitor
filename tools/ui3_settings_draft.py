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
        devices.dispatch({"action":"configure","hosts":["192.0.2.40"],"username":"fixture",
                          "password":"fixture-only-password","remember":False})
        page.reload()
        bar = page.locator("#settings-draft-actions")
        hosts = page.locator("#hosts")
        expect(hosts).to_be_editable(timeout=4000)
        expect(bar).to_be_hidden()
        hosts.fill("192.0.2.41")
        expect(bar).to_be_visible(timeout=2000)
        hosts.fill("192.0.2.40")
        expect(bar).to_be_hidden()
        hosts.fill("192.0.2.41")
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator("[data-view=overview]").first.click()
        expect(hosts).to_have_value("192.0.2.41")
        expect(bar).to_be_visible()
        bar.get_by_role("button", name="되돌리기", exact=True).click()
        expect(hosts).to_have_value("192.0.2.40")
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

        from tools.settings_policy_readback_browser import panel
        cadence = panel(page)
        interval = cadence.get_by_label("업무 주기",exact=True)
        offhours = cadence.get_by_label("비업무 주기",exact=True)
        save = cadence.get_by_role("button",name="수집 정책 저장")
        expect(interval).to_have_value("60")
        def is_policy(request):
            return (request.url.endswith("/api/desktop/analysis") and
                    request.post_data_json.get("source")=="/api/v15/collection-policy")
        for seconds in (300, 120, 60):
            preset = cadence.get_by_role("button",name=f"항상 {seconds//60}분",exact=True)
            preset.click()
            cadence.get_by_role("button",name="입력에 반영").click()
            expect(interval).to_have_value(str(seconds))
            expect(offhours).to_have_value(str(seconds))
            blocked = []
            def hold_cadence_requests(route):
                body=route.request.post_data_json
                if body.get("source")=="/api/v15/collection-policy" and (
                        "fields" in body or len(blocked)==1):
                    blocked.append(route)
                    return
                route.continue_()
            endpoint = "**/api/desktop/analysis"
            page.route(endpoint, hold_cadence_requests)
            try:
                with page.expect_request(lambda request:is_policy(request) and "fields" in request.post_data_json):
                    save.click()
                expect(interval).to_be_disabled()
                expect(preset).to_be_disabled()
                expect(cadence).to_have_attribute("data-settings-saving","true")
                page.locator("[data-settings-tab=quality]").click()
                expect(cadence).to_be_visible()
                with page.expect_request(lambda request:is_policy(request) and "fields" not in request.post_data_json):
                    blocked[0].continue_()
                expect(interval).to_be_disabled()
                expect(preset).to_be_disabled()
                assert devices.profiles.poll_interval() == seconds
                blocked[1].continue_()
                expect(interval).to_be_editable()
                expect(preset).to_have_attribute("aria-pressed", "true")
                expect(cadence.get_by_role("status")).to_contain_text("수집 주기를 저장했습니다.")
                expect(cadence.locator("[data-cadence-persisted]")).to_contain_text(f"항상 {seconds//60}분")
                expect(cadence).not_to_have_attribute("data-settings-saving","true")
                expect(cadence.get_by_role("button",name="수집 정책 입력 버리기")).to_be_hidden()
            finally:
                page.unroute(endpoint, hold_cadence_requests)
        assert devices.profiles.poll_interval() == 60
        assert not devices.monitor.requests
        expect(notice).to_have_count(0)
        interval.fill("61")
        expect(save).to_be_disabled()
        cadence.get_by_role("button",name="수집 정책 입력 버리기").click()
        expect(interval).to_have_value("60")
        offhours.fill("120")
        interval.fill("61")
        save.click()
        expect(cadence.get_by_role("status")).to_contain_text("수집 주기를 저장했습니다.")
        assert devices.profiles.poll_interval() == 61
        open_settings_category(page, "감시 및 알림")
        page.locator("#alerts-enabled").check()
        expect(bar).to_be_visible()
        bar.get_by_role("button", name="저장", exact=True).click()
        expect(bar).to_be_hidden()
        expect(page.locator("#alerts-enabled")).to_be_checked()
        assert not devices.monitor.requests

        # The two settings have independent save points. A later failed alert
        # write must preserve its draft and never repeat the confirmed cadence.
        mutations = []
        def observe_policy(request):
            if is_policy(request) and "fields" in request.post_data_json:
                mutations.append("collection_policy")
        page.on("request",observe_policy)
        cadence=panel(page)
        interval.fill("62")
        save.click()
        expect(cadence.get_by_role("status")).to_contain_text("수집 주기를 저장했습니다.")
        expect(interval).to_have_value("62")
        open_settings_category(page, "감시 및 알림")
        page.locator("#alerts-enabled").uncheck()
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
        expect(page.locator("#alerts-save-state")).to_contain_text("시험 저장 실패")
        expect(bar).to_be_visible()
        expect(page.locator("#alerts-enabled")).not_to_be_checked()
        assert mutations == ["collection_policy", "alerts"]
        assert devices.profiles.poll_interval() == 62
        assert devices.profiles.alerts_enabled() is True
        bar.get_by_role("button", name="되돌리기", exact=True).click()
        expect(bar).to_be_hidden()
        expect(page.locator("#alerts-enabled")).to_be_checked()
        assert mutations == ["collection_policy", "alerts"]
        page.remove_listener("request",observe_policy)
        page.unroute("**/api/desktop/devices",fail_alert_save)
        assert not devices.monitor.requests
        page.reload()
        panel(page)
        expect(interval).to_have_value("62")
        open_settings_category(page,"감시 및 알림")
        expect(page.locator("#alerts-enabled")).to_be_checked()
        def open_retention():
            open_settings_category(page, "데이터 관리")
            details=page.locator("#settings-storage-details")
            if details.count() and not details.evaluate("node=>node.open"):
                details.locator(":scope > summary").click()

        open_retention()
        reference=page.locator("#raw-history-policy-reference")
        expect(reference).to_contain_text("자동 정리하지 않습니다")
        for ident in ("raw-history-options","raw-history-days","save-raw-history-days","cancel-raw-history-days"):
            expect(page.locator("#"+ident)).to_have_count(0)
        assert devices.raw_history_choice.get() is None
        page.reload()
        open_retention()
        expect(reference).to_contain_text("별도 설정 없음")
        assert devices.raw_history_choice.get() is None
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
