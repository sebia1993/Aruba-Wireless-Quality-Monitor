"""Primary cadence is independent of notifications and service handoff."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw,server(Path(tmp)) as (url,token,devices),pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as br:
        page=br.new_page(viewport={"width":1366,"height":768})
        devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
        page.goto(url+"#settings="+token)
        page.locator('#nav [data-view="settings"]').click()
        page.get_by_role("tab",name="수집 주기").click()
        expect(page.locator("#v15-collection-policy-panel")).to_be_visible()
        expect(page.locator("#alerts-enabled")).to_be_hidden()
        expect(page.locator("#settings-manual-cadence")).to_have_js_property("open",False)
        expect(page.locator("[data-cadence-effective]")).to_contain_text("현재 기본 주기 ·")
        expect(page.locator("[data-cadence-effective]")).to_be_visible()
        expect(page.locator("#v15-collection-policy-panel")).not_to_contain_text("UI-013")
        expect(page.get_by_role("button",name="수집 진단 화면 열기")).to_have_count(0)
        expect(page.locator("#v15-self-diagnostics-panel")).to_be_hidden()
        page.locator("#settings-self-diagnostics > summary").press("Enter")
        expect(page.locator("#v15-self-diagnostics-panel")).to_be_visible()
        page.locator("#settings-self-diagnostics > summary").press("Enter")
        expect(page.locator("#prepare-handoff")).to_be_hidden()
        expect(page.locator("#v15-per-wlc-select")).to_be_hidden()
        advanced=page.locator("#settings-device-collection-advanced")
        advanced.locator(":scope > summary").press("Enter")
        expect(page.locator("#v15-per-wlc-select")).to_be_visible()
        advanced.locator(":scope > summary").press("Enter")
        expect(page.locator("#v15-per-wlc-select")).to_be_hidden()
        page.get_by_role("tab",name="감시 및 알림").click()
        expect(page.locator("#alerts-enabled")).to_be_visible()
        expect(page.locator("#v15-hang-advanced-details")).not_to_have_attribute("open","")
        page.get_by_role("tab",name="장비 및 계정").click()
        page.locator("#settings-service-advanced > summary").press("Enter")
        expect(page.locator("#prepare-handoff")).to_be_visible()
        page.locator("#settings-service-advanced > summary").press("Enter")
        expect(page.locator("#prepare-handoff")).to_be_hidden()
        assert not devices.monitor.requests
    print("Desktop cadence and alerts in separate menus; per-device advanced controls open by keyboard and close again")

if __name__=="__main__":main()
