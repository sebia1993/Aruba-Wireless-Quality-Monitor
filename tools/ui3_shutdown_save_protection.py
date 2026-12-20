"""Shutdown keeps unrelated browser tabs and protected edits/saves open."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server


def check(browser,path,kind):
    lifecycle=["running"]
    with server(path,lifecycle=lambda:lifecycle[0]) as (url,token,devices):
        devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
        page=browser.new_context().new_page()
        unrelated=page.context.new_page()
        unrelated.goto("about:blank")
        sibling=page.context.new_page()
        sibling.goto(url+"#settings="+token)
        expect(sibling.locator('#nav [data-view="settings"]')).to_be_visible()
        page.goto(url+"#settings="+token)
        page.set_default_timeout(6000)
        pending=[]
        actions=[]
        def select(route):
            req=route.request.post_data_json
            actions.append(req["action"])
            if kind in ("pending","unconfirmed") and req["action"]=="set_display_preferences":
                pending.append(route)
            else:
                route.continue_()
        page.route("**/api/desktop/devices",select)
        page.locator('#nav [data-view="settings"]').click()
        page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
        if kind=="draft":
            page.locator('[data-settings-tab="collection"]').click()
            expect(page.locator("#interval")).to_be_visible()
            page.locator("#interval").fill("275")
        elif kind in ("pending","unconfirmed"):
            with page.expect_request(lambda req:req.url.endswith("/api/desktop/devices") and
                                     req.post_data_json.get("action")=="set_display_preferences"):
                page.get_by_role("switch",name="다크 모드").click()
            assert len(pending)==1
            if kind=="unconfirmed":
                pending.pop().fulfill(status=409,json={"error":"fixture write uncertain"})
                expect(page.locator("#notice")).to_contain_text("저장을 확인하지 못했습니다")
        banner=page.locator("#desktop-shutdown-status")
        # A sibling tab that has not observed shutdown must not be closed
        # merely because it shares the AWQM origin and authenticated session.
        expect(banner).to_be_hidden()
        expect(sibling.locator("#desktop-shutdown-status")).to_be_hidden()
        assert not page.is_closed() and not sibling.is_closed()
        lifecycle[0]="shutdown_requested"
        page.evaluate("void window.awqmRefreshDevices()")
        expect(banner).to_be_visible()
        if kind=="clean":
            expect(banner).to_contain_text("이 탭을 닫아도 됩니다")
        else:
            expect(banner).to_contain_text("저장되지 않은 내용이 있을 수 있습니다")
            expect(banner).not_to_contain_text("이 탭을 닫아도 됩니다")
        if kind=="draft":
            expect(page.locator("#interval")).to_have_value("275")
        for held in pending:
            held.fulfill(status=503,json={"reason":"desktop_shutdown"})
        mark=len(actions)
        page.evaluate("""() => {
          void window.awqmRefreshDevices();
          document.dispatchEvent(new Event("visibilitychange"));
        }""")
        expect(page.locator("#desktop-shutdown-status")).to_be_visible()
        expect(banner).to_contain_text("이 탭을 닫아도 됩니다" if kind=="clean" else "저장되지 않은 내용이 있을 수 있습니다")
        page.wait_for_timeout(200)
        assert len(actions)==mark
        assert not page.is_closed() and not sibling.is_closed() and not unrelated.is_closed()
        assert not devices.monitor.requests
        page.context.close()


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, pw.chromium.launch(
        executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        for state in ("clean","draft","pending","unconfirmed"):
            check(browser,Path(tmp)/state,state)
    print("Shutdown keeps clean, draft, pending and unconfirmed tabs; no polling restart and no sibling or unrelated tab closes")


if __name__=="__main__":
    main()
