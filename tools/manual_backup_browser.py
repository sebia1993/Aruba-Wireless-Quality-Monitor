"""Manual backup through real Desktop HTTP/UI and a synthetic current writer."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server
from tools.settings_backup_status_browser import data
from awqm.maintenance import Maintenance,BackgroundMaintenance,verify
from awqm.storage import Store
from awqm.backup_schedule import BackupScheduleStore

def main():
    with TemporaryDirectory() as tmp,sync_playwright() as p:
        root=Path(tmp)
        with server(root/"desktop") as (url,token,devices),Store(root/"synthetic-data",mode="diagnostic") as store:
            target=root/"synthetic-backups"
            bg=BackgroundMaintenance(Maintenance(store,target,core_only=True,desktop=True,
                backup_schedule_root=devices.profiles.root,backup_owner_authorized=lambda:True,
                usage=lambda _:SimpleNamespace(total=100*10**9,free=80*10**9)))
            runtime=SimpleNamespace(maintenance=bg)
            try:
                with patch.object(devices.operations.diagnostics,"_runtime",runtime),p.chromium.launch(
                        executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
                    page=browser.new_page();page.goto(url+"#settings="+token)
                    data(page)
                    panel=page.locator("#local-manual-backup")
                    start=panel.get_by_role("button",name="지금 수동 백업",exact=True)
                    status=panel.get_by_role("status")
                    expect(start).to_be_enabled()
                    page.once("dialog",lambda d:d.dismiss());start.click()
                    expect(status).to_have_text("백업을 취소했습니다. 새 파일을 만들지 않았습니다.")
                    expect(start).to_be_enabled()
                    assert not list(target.iterdir())
                    page.once("dialog",lambda d:d.accept());start.click()
                    expect(status).to_contain_text("검증된 백업 생성 완료",timeout=15000)
                    [archive]=list(target.iterdir())
                    complete=verify(archive)
                    assert complete["include_raw"] and complete["include_aggregates"]
                    assert not BackupScheduleStore(devices.profiles.root).read().policy.enabled
                    assert not devices.monitor.requests
                    page.reload()
                    data(page)
                    expect(status).to_contain_text("검증된 백업 생성 완료")
                    assert list(target.iterdir())==[archive]
            finally:bg.close()
    print("Manual backup Desktop: cancel 0, approved verified 1, reload no duplicate, schedule off, SSH 0")
if __name__=="__main__":main()
