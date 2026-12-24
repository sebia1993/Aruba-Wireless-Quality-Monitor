"""Actual Desktop raw-only cross-month backup review, with no mutation."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from playwright.sync_api import expect,sync_playwright
from awqm.maintenance import verified_backup
from awqm.manual_history_plan import ManualHistoryPlanner
from awqm.manual_history_web import ManualHistoryReview
from awqm.quality_ledger import QualityLedger
from awqm.storage import Store,day_start
from awqm.storage_locations import desktop_backup_binding
from tools.browser_device_validation import server
from tools.settings_backup_status_browser import data

def run_case(qualified=False):
    from awqm.model import Radio
    from awqm.manual_history_execution import AggregateDayResult
    from awqm.manual_history_raw_review import RawSelectionProtection
    with TemporaryDirectory() as temp,sync_playwright() as pw:
        root=Path(temp).resolve()
        state=root/"history-fixture"
        days=("20261031","20261101")
        with Store(state/"data",mode="diagnostic") as store:
            QualityLedger(store)
            for day in (*days,"20261102"):
                store.save(Radio("r","ap","a","wlc","5GHz",36,day_start(day)+3600,
                                 utilization=10,interference=2,noise=-95,clients=1,source="aos8-cli-unvalidated",epoch="e"))
            for day in days:
                store.aggregate_day(day,day_start("20261103"))
            (state/"backup").mkdir()
            verified_backup(store,state/"backup"/("manual-"+"a"*32),include_aggregates=True,
                include_raw=True,usage=lambda _:SimpleNamespace(total=10**12,free=10**11),
                desktop_binding=desktop_backup_binding(state),authorized=lambda:True)
        before={p.relative_to(state):p.read_bytes() for p in state.rglob("*") if p.is_file()}
        calls=[]
        class FixtureCandidate:
            def available(self,plan):
                return qualified and plan.kinds==("raw",)
            def execute(self,planner,receipt,selected,kinds,*,proof,owner,quiescent,approved):
                assert type(proof) is RawSelectionProtection
                assert proof.plan.receipt==receipt and approved is True and quiescent() is True
                assert selected==days and kinds==("raw",) and proof.backup.parent==state/"backup"
                calls.append((selected,kinds))
                # Browser qualification of consent and routing; never delete here.
                return tuple(AggregateDayResult(day,"raw","completed",1) for day in selected)
        review=ManualHistoryReview(ManualHistoryPlanner(state/"data"),state_root=state,
                                   candidate=FixtureCandidate() if qualified else None)
        with server(root/"desktop") as (url,key,devices),pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            with patch.object(devices.operations,"_manual_history",review):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                data(page)
                panel=page.locator("#local-manual-history")
                panel.locator("summary").click()
                panel.get_by_label("시작일").fill("2026-10-31")
                panel.get_by_label("종료일").fill("2026-11-02")
                panel.get_by_role("button",name="기간 집계").click()
                for date in ("2026-10-31","2026-11-01"):
                    panel.get_by_role("checkbox",name=date,exact=False).check()
                expect(panel.get_by_role("checkbox",name="2026-11-02",exact=False)).not_to_be_checked()
                panel.get_by_role("checkbox",name="Radio 원시",exact=True).check()
                panel.get_by_role("button",name="선택 내용 확인").click()
                expect(panel.get_by_role("status",name="이력 검토 상태")).to_contain_text("Radio 원시 2건")
                panel.get_by_role("button",name="검토할 백업 후보 보기").click()
                picker=panel.get_by_label("선택 날짜 검토용 백업")
                expect(picker.locator("option")).to_have_count(2)
                picker.select_option(index=1)
                panel.get_by_role("button",name="선택한 백업 검증").click()
                expect(panel.get_by_role("status",name="백업 검토 상태")).to_contain_text("해당 날짜의 자료와 보호 범위를 확인했습니다.")
                panel.get_by_role("button",name="이 백업 검토만 확인").click()
                expect(panel.get_by_role("status",name="백업 검토 상태")).to_contain_text("삭제는 실행하거나 예약하지 않았습니다.")
                final=panel.get_by_role("button",name="선택한 날짜 삭제",exact=True)
                if qualified:
                    expect(final).to_be_visible()
                    dialogs=[]
                    def reject(dialog):
                        dialogs.append(dialog.message)
                        dialog.dismiss()
                    page.once("dialog",reject)
                    final.click()
                    assert len(dialogs)==1 and all(day in dialogs[0] for day in ("2026-10-31","2026-11-01"))
                    assert not calls
                    expect(final).to_be_enabled()
                    page.once("dialog",lambda dialog:dialog.accept())
                    final.click()
                    expect(panel.get_by_role("status",name="이력 검토 상태")).to_contain_text("선택한 날짜 2개, 2건 정리 완료")
                    assert calls==[(days,("raw",))]
                    expect(final).not_to_be_visible()
                else:
                    expect(final).not_to_be_visible()
                    panel.get_by_role("button",name="선택·검토 취소").click()
                expect(panel.get_by_text("선택 날짜 0개",exact=True)).to_be_visible()
                assert not devices.monitor.requests
        assert {p.relative_to(state):p.read_bytes() for p in state.rglob("*") if p.is_file()}==before
    print("Raw two cross-month dates; "+("fixture final approval and one-way route" if qualified else "exact saved point, cancel and disabled writer")+": actual browser PASS")

def main():
    run_case(False)
    run_case(True)

if __name__=="__main__":main()
