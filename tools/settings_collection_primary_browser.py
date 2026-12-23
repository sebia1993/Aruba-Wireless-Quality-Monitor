"""Primary cadence and Windows notification controls before optional WLC settings."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw,server(Path(tmp)) as (url,token,devices),pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as br:
        page=br.new_page(viewport={"width":1366,"height":768})
        page.goto(url+"#settings="+token)
        page.locator('#nav [data-view="settings"]').click()
        page.get_by_role("tab",name="수집 및 알림").click()
        expect(page.locator("#v15-collection-policy-panel")).to_be_visible()
        expect(page.locator("#alerts-enabled")).to_be_visible()
        expect(page.locator("#v15-self-diagnostics-panel")).to_be_hidden()
        page.locator("#settings-self-diagnostics > summary").press("Enter")
        expect(page.locator("#v15-self-diagnostics-panel")).to_be_visible()
        page.locator("#settings-self-diagnostics > summary").press("Enter")
        expect(page.locator("#prepare-handoff")).to_be_hidden()
        page.locator("#settings-service-advanced > summary").press("Enter")
        expect(page.locator("#prepare-handoff")).to_be_visible()
        page.locator("#settings-service-advanced > summary").press("Enter")
        expect(page.locator("#prepare-handoff")).to_be_hidden()
        expect(page.locator("#v15-per-wlc-select")).to_be_hidden()
        expect(page.locator("#v15-hang-advanced-details")).not_to_have_attribute("open","")
        advanced=page.locator("#settings-device-collection-advanced")
        advanced.locator(":scope > summary").press("Enter")
        expect(page.locator("#v15-per-wlc-select")).to_be_visible()
        advanced.locator(":scope > summary").press("Enter")
        expect(page.locator("#v15-per-wlc-select")).to_be_hidden()
        assert not devices.monitor.requests
    print("Desktop cadence and alerts visible; per-device advanced controls open by keyboard and close again")

if __name__=="__main__":main()
