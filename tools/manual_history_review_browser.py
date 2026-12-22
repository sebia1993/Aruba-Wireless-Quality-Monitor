"""Real Desktop data-settings route smoke on a synthetic, closed Radio DB."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.manual_history_plan import ManualHistoryPlanner
from awqm.manual_history_web import ManualHistoryReview
from awqm.storage import AGG_SCHEMA, day_start
from tools.browser_device_validation import server
from tools.settings_backup_status_browser import data


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        with server(Path(tmp)/"desktop") as (url,key,devices):
            ops = devices.operations
            path = ops.storage_paths.collection
            path.mkdir(parents=True,exist_ok=True)
            monthly = path/"radio_1h_202611.db"
            with closing(sqlite3.connect(monthly)) as db:
                db.execute(AGG_SCHEMA)
                for day in ("20261111","20261112","20261114"):
                    db.execute("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (day_start(day),"ap","epoch","5",36,"fixture",1,1,0,0,0,0,0,0,0,None,None,None,0))
                db.commit()
            before=monthly.read_bytes()
            planner=ManualHistoryPlanner(path,wall_clock=lambda:day_start("20261115"))
            with patch.object(ops,"_manual_history",ManualHistoryReview(planner)), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                data(page)
                panel=page.locator("#local-manual-history")
                panel.locator("summary").click()
                panel.get_by_label("시작일").fill("2026-11-11")
                panel.get_by_label("종료일").fill("2026-11-14")
                panel.get_by_role("button",name="기간 집계").click()
                expect(panel.get_by_text("선택 날짜 0개",exact=True)).to_be_visible()
                expect(panel.get_by_role("button",name="선택 내용 확인")).to_be_disabled()
                expect(panel.get_by_role("status")).to_have_text("집계가 끝났습니다. 검토할 날짜를 직접 선택하세요.")
                panel.get_by_role("checkbox",name="2026-11-11",exact=False).check()
                panel.get_by_role("checkbox",name="2026-11-14",exact=False).check()
                expect(panel.get_by_role("checkbox",name="2026-11-12",exact=False)).not_to_be_checked()
                expect(panel.get_by_role("checkbox",name="2026-11-13",exact=False)).to_be_disabled()
                panel.get_by_role("checkbox",name="1시간 집계",exact=True).check()
                panel.get_by_role("button",name="선택 내용 확인").click()
                expect(panel.get_by_role("status")).to_contain_text(
                    "검토 대상: 2026-11-11, 2026-11-14. 1시간 집계 2건.")
                expect(panel.get_by_role("status")).to_contain_text("삭제할 수 없습니다.")
                panel.get_by_role("button",name="선택·검토 취소").click()
                expect(panel.get_by_text("선택 날짜 0개",exact=True)).to_be_visible()
                assert monthly.read_bytes()==before
                assert not devices.monitor.requests
    print("manual_history_review: actual Desktop browser passed; no storage mutation")


if __name__=="__main__":
    main()
