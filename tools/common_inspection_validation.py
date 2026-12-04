"""Exercise explicit local collection controls in the shared operator header."""
from tempfile import TemporaryDirectory

from playwright.sync_api import expect

from tools.browser_navigation import open_view


def verify_global_inspection(browser, server):
    with TemporaryDirectory() as root, server(root) as (url, token, devices):
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        control = page.locator("#inspection-toggle")
        status = page.locator("#inspection-state")
        actions = []
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        def record(request):
            if request.method == "POST" and request.url.endswith("/api/desktop/devices"):
                action = request.post_data_json["action"]
                if action in ("start_all", "stop_all", "configure_start", "prepare_handoff", "enable_local"):
                    actions.append(action)

        page.on("request", record)
        try:
            page.goto(url + "#settings=" + token)
            expect(status).to_have_text("장비 미등록")
            expect(control).to_be_disabled()
            open_view(page, "settings")
            page.locator("#username").fill("fixture")
            page.locator("#password").fill("fixture-only-password")
            page.locator("#hosts").fill("192.0.2.11\n192.0.2.12")
            page.locator("#save").click()
            expect(control).to_be_enabled()
            approval = page.locator("#test-results [data-approval-owner='WLC-2']")
            expect(approval).to_have_text("현장 승인 전")
            open_view(page, "observations")
            assert page.evaluate("!window.awqmCanOpenApproval('WLC-3')")
            assert page.evaluate("window.awqmOpenApproval('WLC-2')")
            expect(approval).to_be_focused()
            expect(approval).to_be_visible()
            for view in ("overview", "observations", "noc", "workbench"):
                open_view(page, view)
                expect(control).to_be_visible()
            assert not actions and not devices.monitor.requests

            def deny_start(route):
                if route.request.post_data_json["action"] == "start_all":
                    route.fulfill(status=409, json={"error": "다른 수집기가 실행 중입니다."})
                else:
                    route.continue_()

            page.route("**/api/desktop/devices", deny_start)
            control.click()
            expect(page.locator("#notice")).to_contain_text("다른 수집기가 실행 중")
            expect(control).to_be_enabled()
            assert actions == ["start_all"] and not devices.monitor.requests
            page.unroute("**/api/desktop/devices", deny_start)
            actions.clear()
            control.click()
            expect(status).to_have_text("점검 중 2/2")
            expect(page.locator("#heading")).to_contain_text("장애 분석")
            assert devices.monitor.requests == [("WLC-1", False), ("WLC-2", False)]
            open_view(page, "noc")
            page.get_by_role("button", name="전체 화면", exact=True).click()
            expect(page.get_by_role("button", name="전체 화면 종료", exact=True)).to_be_visible()
            assert control.evaluate("el => document.fullscreenElement.contains(el)")
            control.click()
            expect(status).to_have_text("점검 중지")
            expect(control).to_have_text("점검 시작")
            assert not devices.handoff_pending and not devices.monitored
            assert len(devices.monitor.requests) == 2
            page.get_by_role("button", name="전체 화면 종료", exact=True).click()

            open_view(page, "observations")
            control.click()
            expect(status).to_have_text("점검 중 2/2")
            assert len(devices.monitor.requests) == 4
            assert actions == ["start_all", "stop_all", "start_all"]
            open_view(page, "operations")
            page.locator("#prepare-handoff").click()
            expect(status).to_have_text("서비스 전환 준비")
            expect(control).to_be_disabled()
            assert len(devices.monitor.requests) == 4
            assert not errors, errors
        finally:
            page.close()
