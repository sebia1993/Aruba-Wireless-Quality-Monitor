"""Real Desktop data-management surface, synthetic profile and no SSH."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server
from tools.settings_backup_status_browser import data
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
            data(page)
            panel=page.locator("#settings-observation-backup #local-backup-schedule")
            expect(page.locator("#settings-backup-primary")).to_have_js_property("open",False)
            expect(page.locator("#settings-observation-backup")).to_contain_text("기본 간격은 6시간")
            expect(panel).to_contain_text("예약 꺼짐")
            check=panel.get_by_role("checkbox",name="자동 백업 활성화")
            save=panel.get_by_role("button",name="예약 설정 저장")
            expect(save).to_be_enabled()
            expect(check).not_to_be_checked()
            expect(panel.get_by_label("간격(시간)")).to_have_value("6")
            expect(panel).to_contain_text("최근 예약 상태 변경: 백업 위치 사용 불가")
            expect(panel).to_contain_text("조건이 회복될 때 확인")
            store=BackupScheduleStore(devices.profiles.root)
            check.check()
            expect(panel.get_by_role("status")).to_contain_text("저장하지 않은 예약 변경")
            page.once("dialog",lambda dialog:dialog.dismiss())
            page.locator("#settings-tab-collection").click()
            expect(panel).to_be_visible()
            expect(check).to_be_checked()
            page.once("dialog",lambda dialog:dialog.dismiss())
            panel.get_by_role("button",name="현재 예약 다시 확인").click()
            expect(check).to_be_checked()
            page.once("dialog",lambda dialog:dialog.accept())
            page.locator("#settings-tab-collection").click()
            expect(panel).to_have_count(0)
            assert not store.read().policy.enabled
            devices.operations.diagnostics._persisted_backup_event.update(
                state="recovered",cause="verified",retry="next_slot")
            data(page)
            expect(panel).to_contain_text("예약 백업 정상화 · 새 백업 검증 완료")
            expect(check).not_to_be_checked()
            check.check()
            page.once("dialog",lambda dialog:dialog.dismiss())
            save.click()
            assert not store.read().policy.enabled
            page.once("dialog",lambda dialog:dialog.accept())
            save.click()
            expect(panel.get_by_role("status")).to_have_text("예약 설정 저장 완료")
            assert store.read().policy.enabled
            expect(panel).not_to_have_attribute("data-settings-dirty","true")
            expect(panel).not_to_have_attribute("data-settings-saving","true")
            page.reload()
            data(page)
            expect(check).to_be_checked()
            expect(panel.get_by_label("간격(시간)")).to_have_value("6")
            expect(panel).to_contain_text("다음 예약")
            expect(panel.get_by_role("status")).to_have_text("현재 저장된 예약 설정")
            check.uncheck()
            page.once("dialog",lambda dialog:dialog.accept())
            save.click()
            expect(panel.get_by_role("status")).to_have_text("예약 설정 저장 완료")
            assert not store.read().policy.enabled
            assert not devices.monitor.requests
    print("Desktop schedule: default off/6h, canceled consent no write, enabled persisted, reload and disable; zero SSH.")
if __name__=="__main__":main()
