"""S08/S09 live refusal and paused onboarding have distinct attention and focus."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server
from tools.settings_site_row_browser import enter

def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw,pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser,server(Path(tmp)) as (url,key,devices):
        profiles=devices.profiles
        devices.dispatch({"action":"configure","username":"fixture","password":"synthetic",
                          "remember":False,"hosts":["192.0.2.1","192.0.2.2"]})
        devices.dispatch({"action":"stage_device_batch","raw":"192.0.2.3\n192.0.2.4",
                          "revision":devices.observation_scope_revision})
        normal,failed,held,paused=profiles.list()
        devices.checks[failed.id]="auth_failed"
        fingerprint="SHA256:"+"A"*43
        with profiles._database() as db:
            db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",(held.host,fingerprint))
        for p in (held,paused):
            receipt=profiles.device_batch_credential(p)[0]
            assert profiles.record_device_batch_review(p,receipt,"role_unknown",unknown_key=fingerprint if p.id==held.id else None)
        profiles.set_collection_paused(paused,True)
        page=browser.new_page(viewport={"width":1366,"height":768})
        enter(page,url,key)
        page.get_by_label("표 정렬 (표시만 변경)").select_option("name-asc")
        rows=page.locator("#test-results tr[data-id]")
        expect(rows.nth(0)).to_have_attribute("data-id",failed.id)
        expect(rows.nth(1)).to_have_attribute("data-id",held.id)
        expect(page.locator("#test-summary")).to_contain_text("확인 필요 2대")
        page.locator("#device-attention-only").click()
        expect(rows).to_have_count(2)
        expect(rows.first).to_have_attribute("data-id",failed.id)
        expect(rows.nth(1)).to_have_attribute("data-id",held.id)
        page.locator("#device-attention-only").click()
        expect(rows).to_have_count(4)
        fail=page.locator(f'#test-results tr[data-id="{failed.id}"]')
        expect(fail).to_contain_text("로그인 거부")
        fail.get_by_role("button",name="상세 보기",exact=False).click()
        expect(page.locator("#settings-device-selected-reason")).to_contain_text("로그인 거부")
        expect(page.locator("#settings-device-selected-next")).to_contain_text("계정")
        pause=page.locator(f'#test-results tr[data-id="{paused.id}"]')
        expect(pause).to_contain_text("사용자 일시정지")
        pause.get_by_role("button",name="상세 보기",exact=False).click()
        expect(page.locator("#settings-device-selected-reason")).to_contain_text("사용자 일시정지")
        expect(page.locator("#settings-device-selected-next")).to_contain_text("사용자 승인")
        edit=fail.get_by_role("button",name="지점·건물 표시명 편집",exact=False)
        edit.focus();page.evaluate("window.awqmRefreshDevices()")
        expect(edit).to_be_focused()
        held_row=page.locator(f'#test-results tr[data-id="{held.id}"]')
        role=held_row.get_by_role("button",name="MM로 선택",exact=True)
        expect(role).to_be_visible()
        role.focus();page.evaluate("window.awqmRefreshDevices()")
        expect(role).to_be_focused()
        if not devices.monitor.requests:
            print("S08/S09 live refusal prioritized, paused held separate, exact row edit focus restored; no device requests")
        else:raise AssertionError("unexpected synthetic transport")
if __name__=="__main__":main()
