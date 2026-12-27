"""Synthetic Hang controls: confirmed state, explicit writes, no operator edit."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect, sync_playwright
from awqm.service_config import load_hang_policy
from tools.browser_device_validation import server
from tools.browser_validation import login
from tools.ui3_hang_validation import service_server
from tools.ui3_wlc_scope_tabs import synthetic_view

def open_panel(page):
    page.locator('#nav [data-view="settings"]').click()
    page.locator("[data-settings-tab=quality]").click()
    details=page.locator("#v15-hang-advanced-details")
    details.locator(":scope > summary").click()
    expect(details.get_by_role("heading",name="AP 통신 정지 의심 감시(Hang)")).to_be_visible()
    return details

def main():
    chromium=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp);view=synthetic_view(root/"rows")
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=chromium) as br:
            page=br.new_page();page.goto(url+"#settings="+key)
            panel=open_panel(page); group=panel.get_by_role("group",name="AP 통신 정지 의심 감시(Hang) 설정")
            enable=group.get_by_role("button",name="켜기",exact=True)
            disable=group.get_by_role("button",name="끄기",exact=True)
            expect(enable).to_have_attribute("aria-pressed","true")
            enable.press("Enter")
            assert load_hang_policy(devices.profiles.root).enabled
            disable.press("Enter")
            expect(disable).to_have_attribute("aria-pressed","true")
            expect(disable).to_be_focused()
            assert not load_hang_policy(devices.profiles.root).enabled
            enable.click()
            expect(enable).to_have_attribute("aria-pressed","true")
            assert load_hang_policy(devices.profiles.root).enabled
            assert not devices.monitor.requests
        srv=root/"https";srv.mkdir()
        with service_server(srv,view) as (url,spki), pw.chromium.launch(executable_path=chromium,args=[
            "--ignore-certificate-errors-spki-list="+spki]) as br:
            operator=br.new_page();login(operator,url,"operator")
            expect(open_panel(operator).get_by_role("group",name="AP 통신 정지 의심 감시(Hang) 설정")).to_have_count(0)
            admin=br.new_page();login(admin,url,"admin")
            panel=open_panel(admin)
            disable=panel.get_by_role("button",name="끄기",exact=True)
            disable.click()
            expect(disable).to_have_attribute("aria-pressed","true")
            expect(panel.get_by_role("status")).to_contain_text("서비스를 다시 시작")
    print("Desktop Hang explicit choices and authenticated Service admin/operator separation PASS")

if __name__=="__main__":
    main()
