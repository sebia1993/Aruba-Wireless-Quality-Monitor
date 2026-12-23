"""Real Desktop data-settings route smoke on a synthetic, closed Radio DB."""
from contextlib import closing
import os
from pathlib import Path
from types import SimpleNamespace
import sqlite3
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.manual_history_plan import ManualHistoryPlanner
from awqm.manual_history_web import ManualHistoryReview
from awqm.storage import AGG_SCHEMA, Store, day_start
from awqm.maintenance import verified_backup
from awqm.quality_ledger import QualityLedger
from tools.browser_device_validation import server
from tools.settings_backup_status_browser import data


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        with server(Path(tmp)/"desktop") as (url,key,devices):
            ops = devices.operations
            state=Path(tmp).resolve()/"history-view-fixture"
            path=state/"data"
            monthly=path/"radio_1h_202611.db"
            with Store(path,mode="diagnostic") as store:
                QualityLedger(store)
                with closing(sqlite3.connect(monthly)) as db:
                    db.execute(AGG_SCHEMA)
                    for day in ("20261111","20261112","20261114","20261115"):
                        db.execute("INSERT INTO radio_aggregate VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (day_start(day),"ap","epoch","5",36,"fixture",1,1,0,0,0,0,0,0,0,None,None,None,0))
                    db.commit()
                with store._db(path/"core.db") as db:
                    db.executemany("INSERT INTO aggregate_manifest VALUES (?,1,1,1,1)",
                                   [("20261111",),("20261114",)])
                from awqm.association_history import AssociationHistory
                AssociationHistory(store,"fixture",b"k"*32,{})
                with store._db(path/"association.db") as db:
                    start=day_start("20261115")
                    db.execute("INSERT INTO association_segments VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        ("fixture-id",start,start+60,"fixture-ap","fixture","fixture-radio","5GHz",
                         "fixture-bss","fixture-network","WLC-1","fixture-context",None,None,"unknown","first_observation"))
                verified_backup(store,state/"backup"/("manual-"+"a"*32),include_aggregates=True,
                    usage=lambda _:SimpleNamespace(total=10**12,free=10**11))
            from awqm.hourly_rf_store import HourlyRFStore
            now=day_start("20261113")+7200
            modern=HourlyRFStore(path,clock=lambda:now)
            modern.ingest_samples([dict(site="fixture",physical_ap_id="fixture:02:00:00:00:00:01",
                radio_id="fixture-radio",band="5GHz",observed_at=stamp,ap_name="fixture",
                owner_wlc_id="WLC-1",utilization=20,interference=2,noise=-96,clients=3)
                for stamp in (day_start("20261113")-3600,now-3600)])
            modern.close()
            for file in path.glob("*.db"):
                with closing(sqlite3.connect(file)) as db:
                    db.execute("PRAGMA journal_mode=DELETE").fetchone()
            association_before=(path/"association.db").read_bytes()
            before=monthly.read_bytes()
            modern_before=(path/"hourly-rf-v2.db").read_bytes()
            planner=ManualHistoryPlanner(path,wall_clock=lambda:day_start("20261222"))
            with patch.object(ops,"_manual_history",ManualHistoryReview(planner,state_root=state)), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                data(page)
                panel=page.locator("#local-manual-history")
                panel.locator("summary").click()
                panel.get_by_label("시작일").fill("2026-11-11")
                panel.get_by_label("종료일").fill("2026-11-15")
                panel.get_by_role("button",name="기간 집계").click()
                expect(panel.get_by_text("선택 날짜 0개",exact=True)).to_be_visible()
                expect(panel.get_by_role("button",name="선택 내용 확인")).to_be_disabled()
                expect(panel.get_by_role("status",name="이력 검토 상태")).to_have_text("집계가 끝났습니다. 검토할 수 있는 날짜를 직접 선택하세요.")
                expect(panel.get_by_role("checkbox",name="2026-11-15",exact=False)).to_be_disabled()
                expect(panel.get_by_text("별도 승인 대상 · 보호 중 · 이 작업에서 삭제하지 않음",exact=False)).to_be_visible()
                panel.get_by_role("checkbox",name="2026-11-11",exact=False).check()
                panel.get_by_role("checkbox",name="2026-11-14",exact=False).check()
                expect(panel.get_by_role("checkbox",name="2026-11-12",exact=False)).not_to_be_checked()
                expect(panel.get_by_role("checkbox",name="2026-11-12",exact=False)).to_be_enabled()
                panel.get_by_role("checkbox",name="2026-11-12",exact=False).click()
                expect(panel.get_by_role("checkbox",name="2026-11-12",exact=False)).not_to_be_checked()
                expect(panel.get_by_text("별도 이력 보유",exact=False).filter(has_text="기존 집계·별도 품질 함께 검토 가능")).to_have_count(1)
                expect(panel.get_by_text("별도 이력 보유",exact=False).filter(has_text="별도 품질 날짜 검토 가능")).to_have_count(1)
                expect(panel.get_by_role("checkbox",name="2026-11-13",exact=False)).to_be_enabled()
                panel.get_by_role("checkbox",name="2026-11-13",exact=False).click()
                expect(panel.get_by_role("checkbox",name="2026-11-13",exact=False)).not_to_be_checked()
                expect(panel.get_by_role("status",name="이력 검토 상태")).to_contain_text("서로 다른 검토")
                panel.get_by_role("checkbox",name="1시간 집계",exact=True).check()
                panel.get_by_role("button",name="선택 내용 확인").click()
                expect(panel.get_by_role("status",name="이력 검토 상태")).to_contain_text(
                    "검토 대상: 2026-11-11, 2026-11-14. 1시간 집계 2건.")
                expect(panel.get_by_role("status",name="이력 검토 상태")).to_contain_text("삭제할 수 없습니다.")
                panel.get_by_role("button",name="검토할 백업 후보 보기").click()
                picker=panel.get_by_label("선택 날짜 검토용 백업")
                expect(picker.locator("option")).to_have_count(2)
                expect(picker).to_have_value("")
                picker.select_option(index=1)
                panel.get_by_role("button",name="선택한 백업 검증").click()
                status=panel.get_by_role("status",name="백업 검토 상태")
                expect(status).to_contain_text("해당 날짜의 자료와 보호 범위를 확인했습니다.")
                panel.get_by_role("button",name="이 백업 검토만 확인").click()
                expect(status).to_contain_text("삭제는 실행하거나 예약하지 않았습니다.")
                panel.get_by_role("button",name="선택·검토 취소").click()
                expect(panel.get_by_text("선택 날짜 0개",exact=True)).to_be_visible()
                panel.get_by_role("checkbox",name="2026-11-13",exact=False).check()
                panel.get_by_role("checkbox",name="별도 품질 RF 이력",exact=True).check()
                panel.get_by_role("button",name="선택 내용 확인").click()
                expect(panel.get_by_role("status",name="이력 검토 상태")).to_contain_text("검토 대상: 2026-11-13. 별도 품질 RF 이력")
                panel.get_by_role("button",name="검토할 백업 후보 보기").click()
                expect(picker.locator("option")).to_have_count(2)
                picker.select_option(index=1)
                panel.get_by_role("button",name="선택한 백업 검증").click()
                expect(panel.get_by_role("status",name="백업 검토 상태")).to_contain_text("보호 범위를 확인할 수 없습니다")
                expect(panel.get_by_role("button",name="선택한 날짜 삭제")).to_be_hidden()
                panel.get_by_role("button",name="선택·검토 취소").click()
                panel.get_by_role("checkbox",name="2026-11-12",exact=False).check()
                panel.get_by_role("checkbox",name="별도 품질 RF 이력",exact=True).check()
                expect(panel.get_by_role("button",name="선택 내용 확인")).to_be_disabled()
                panel.get_by_role("checkbox",name="1시간 집계",exact=True).check()
                panel.get_by_role("button",name="선택 내용 확인").click()
                expect(panel.get_by_role("status",name="이력 검토 상태")).to_contain_text("검토 대상: 2026-11-12. 1시간 집계 1건 · 별도 품질 RF 이력")
                panel.get_by_role("button",name="검토할 백업 후보 보기").click()
                expect(picker.locator("option")).to_have_count(2)
                picker.select_option(index=1)
                panel.get_by_role("button",name="선택한 백업 검증").click()
                expect(panel.get_by_role("status",name="백업 검토 상태")).to_contain_text("보호 범위를 확인할 수 없습니다")
                expect(panel.get_by_role("button",name="선택한 날짜 삭제")).to_be_hidden()
                panel.get_by_role("button",name="선택·검토 취소").click()
                assert (path/"association.db").read_bytes()==association_before
                assert monthly.read_bytes()==before
                assert (path/"hourly-rf-v2.db").read_bytes()==modern_before
                assert not devices.monitor.requests
    print("manual_history_review: actual Desktop browser passed; no storage mutation")


if __name__=="__main__":
    main()
