"""Real Desktop data-management surface, synthetic profile and no SSH."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server
from awqm.backup_schedule import BackupScheduleStore

def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        with server(Path(tmp)/"desktop") as (url,token,devices),pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            # The real scheduler/SQLite test proves the producer separately.
            devices.operations.diagnostics._persisted_backup_event={"state":"failed","cause":"location_unavailable",
                "at":1797907200,"slot":1797907200,"next_at":1797928800,"retry":"when_available"}
            page=browser.new_page()
            page.goto(url+"#settings="+token)
            page.locator('#nav [data-view="settings"]').click()
            page.get_by_role("navigation",name="설정 바로가기").get_by_role("button",name="장비 관리",exact=True).click()
            page.locator('[data-settings-tab="data"]').click()
            panel=page.locator("#local-backup-schedule")
            check=panel.get_by_role("checkbox",name="자동 백업 활성화")
            save=panel.get_by_role("button",name="예약 설정 저장")
            expect(save).to_be_enabled()
            expect(check).not_to_be_checked()
            expect(panel.get_by_label("간격(시간)")).to_have_value("6")
            expect(panel).to_contain_text("최근 예약 상태 변경: 백업 위치 사용 불가")
            expect(panel).to_contain_text("조건이 회복될 때 확인")
            store=BackupScheduleStore(devices.profiles.root)
            check.check()
            page.once("dialog",lambda dialog:dialog.dismiss())
            save.click()
            assert not store.read().policy.enabled
            page.once("dialog",lambda dialog:dialog.accept())
            save.click()
            expect(panel.get_by_role("status")).to_have_text("예약 설정 저장 완료")
            assert store.read().policy.enabled
            page.reload()
            page.get_by_role("navigation",name="설정 바로가기").get_by_role("button",name="데이터 관리",exact=True).click()
            expect(check).to_be_checked()
            expect(panel.get_by_role("status")).to_have_text("현재 저장된 예약 설정")
            check.uncheck()
            page.once("dialog",lambda dialog:dialog.accept())
            save.click()
            expect(panel.get_by_role("status")).to_have_text("예약 설정 저장 완료")
            assert not store.read().policy.enabled
            assert not devices.monitor.requests
    print("Desktop schedule: default off/6h, canceled consent no write, enabled persisted, reload and disable; zero SSH.")
if __name__=="__main__":main()
