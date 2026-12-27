"""Actual Desktop browser and owner HTTP read, disposable staged Hang data."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from awqm.data_reset_history import clear_core_hang_history
from awqm.hang_store import HangStore
from awqm.storage import Store
from tools.desktop_http_fixture import server
from tools.settings_backup_status_browser import data
from test_hang_store import AP,sample

def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)/"AWQM"/"desktop"
        (root/"data").mkdir(parents=True)
        core=root/"data"/"core.db"
        with closing(Store(core.parent,recover=False)) as store:
            hang=HangStore(store,clock=lambda:150)
            hang.record_observation(sample())
            hang.operator_action(dict(request_id="private-request",action_type="REPORT",ap_key=AP,
                                      symptom_type="DATA_STALL",note="private-note",
                                      last_ok_step="private-step",action_utc=101),actor="private-actor")
        with closing(sqlite3.connect(core)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            clear_core_hang_history(db)
            db.commit()
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("PRAGMA journal_mode=DELETE")
        before=core.read_bytes()
        with server(root) as (url,key,devices),pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page=browser.new_page()
            page.goto(url+"#settings="+key)
            data(page)
            page.locator("#settings-reset-primary > summary").click()
            panel=page.locator("#desktop-reset-review")
            panel.get_by_text("초기화 이후 보존된 기록",exact=True).click()
            panel.get_by_role("button",name="보존된 조치 기록 보기").click()
            result=panel.locator("[data-retained-operator-records]")
            expect(result).to_contain_text("Hang 운영자 조치")
            expect(result).to_contain_text("신고")
            expect(result).not_to_contain_text("private-")
            assert core.read_bytes()==before
            (root/".awqm-reset-pending.json").write_text("{}")
            panel.get_by_role("button",name="보존된 조치 기록 보기").click()
            expect(result).to_contain_text("조회할 수 없습니다")
            assert core.read_bytes()==before
    print("retained operator browser: actual loopback owner metadata; no mutation")
if __name__=="__main__":
    main()
