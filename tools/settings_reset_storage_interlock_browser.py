"""Actual loopback UI interlock: neither reset nor date cleanup can cross a pending recovery."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from playwright.sync_api import expect,sync_playwright
from tools.desktop_http_fixture import server
from tools.settings_backup_status_browser import data
from awqm.manual_history_raw_candidate import _FENCE

def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp).resolve()/"AWQM"/"desktop"
        with server(root) as (url,key,devices),pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            # Real application guards decide; fixture files never belong to operating data.
            ops=devices.operations
            state=ops.root
            state.mkdir(parents=True,exist_ok=True)
            raw=state/"data"/"radio_5m_202611.db"
            raw.parent.mkdir(parents=True,exist_ok=True)
            raw.write_bytes(b"synthetic untouched")
            history_marker=state/_FENCE
            history_marker.write_bytes(b"synthetic pending history recovery")
            page=browser.new_page(viewport={"width":390,"height":840})
            page.goto(url+"#settings="+key)
            data(page)
            page.locator("#settings-reset-primary > summary").click()
            panel=page.locator("#desktop-reset-review")
            for mode in ("history","full"):
                panel.get_by_label("초기화 범위").select_option(mode)
                panel.get_by_label("백업 여부").select_option("no")
                panel.get_by_role("button",name="초기화 미리보기").click()
                expect(panel.get_by_text("이전 수집 이력 정리의 완료를 확인할 수 없어 초기화를 시작하지 않습니다.",exact=True)).to_be_visible()
                expect(page.get_by_role("dialog",name="초기화 범위 확인")).to_have_count(0)
                assert history_marker.read_bytes()==b"synthetic pending history recovery"
                assert raw.read_bytes()==b"synthetic untouched"
            history_marker.unlink()
            marker=state/".awqm-reset-pending.json"
            marker.write_bytes(b"synthetic pending reset recovery")
            history=page.locator("#local-manual-history")
            history.locator("summary").click()
            history.get_by_label("시작일").fill("2026-11-11")
            history.get_by_label("종료일").fill("2026-11-12")
            history.get_by_role("button",name="기간 집계").click()
            expect(history.get_by_role("status",name="이력 검토 상태")).to_contain_text("이전 초기화의 완료를 확인할 수 없거나 초기화 예약이 남아")
            expect(history.get_by_role("button",name="선택 내용 확인")).to_be_disabled()
            assert marker.read_bytes()==b"synthetic pending reset recovery"
            assert raw.read_bytes()==b"synthetic untouched"
            assert not devices.monitor.requests
    print("C/G/A actual UI reciprocal recovery interlock, 2 reset modes and date cleanup blocked, no deletion")
if __name__=="__main__":main()
