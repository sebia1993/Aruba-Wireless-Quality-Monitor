"""Actual loopback Desktop review with real verified backups and no activation."""
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from playwright.sync_api import expect, sync_playwright

from awqm.maintenance import verified_backup
from awqm.storage import Store
from tools.desktop_http_fixture import server
from tools.settings_backup_status_browser import data


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp).resolve()
        usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
        with Store(root/"data",mode="diagnostic") as store:
            for index,hour in enumerate((7,8,9)):
                backup=verified_backup(store,root/"backup"/("manual-"+str(index)*32),
                                       include_raw=index!=0,usage=usage)
                marker=backup/"manifest.json"
                manifest=json.loads(marker.read_text(encoding="utf-8"))
                manifest["created_at"]=datetime(2026,12,22,hour,tzinfo=timezone.utc).isoformat()
                marker.write_text(json.dumps(manifest),encoding="utf-8")
                if hour==9:
                    with (backup/"core.db").open("ab") as stream:
                        stream.write(b"fixture failed backup")
        read_files=lambda:{str(p.relative_to(root)):p.read_bytes() for d in ("data","backup")
                           for p in (root/d).rglob("*") if p.is_file()}
        before=read_files()
        with server(root) as (base,key,devices), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page=browser.new_page()
            page.goto(base+"#settings="+key)
            data(page)
            panel=page.locator("#desktop-restore-review")
            field=panel.get_by_label("이 시각까지 생성된 백업 찾기 (한국 시간)")
            review=panel.get_by_role("button",name="검증된 백업 시점 확인")
            outcome=panel.get_by_role("status",name="시점 복원 상태")
            field.fill("2026-12-22T18:30")
            review.click()
            expect(outcome).to_contain_text("입력한 시각보다 90분 이전")
            expect(outcome.locator("strong")).to_contain_text(re.compile(r"(오후\s*5|17):00"))
            expect(outcome).to_contain_text("제한 보호본 1개 · 확인 실패 1개")
            expect(panel.get_by_role("button",name="복원 실행")).to_have_count(0)
            field.fill("2026-12-22T17:00")
            review.click()
            expect(outcome).to_contain_text("입력한 시각과 일치")
            field.fill("2026-12-22T16:00")
            review.click()
            expect(outcome).to_contain_text("입력한 시각까지 생성된 전체 관측 이력 백업 중 검증을 통과한 백업이 없습니다.")
            assert not devices.monitor.requests
        assert read_files()==before
        assert not (root/"config/storage-locations.json").exists()
    print("desktop restore review: Chromium/loopback, KST previous verified point, protected/failure, no writes")


def verify_bound_confirm():
    """Browser confirms explicitly on the real Desktop owner/SQLite fixture."""
    from datetime import timedelta
    from tests.test_desktop_observation_restore_http import DesktopObservationRestoreHTTP
    from awqm.storage_locations import resolve_runtime_storage_locations
    fixture=DesktopObservationRestoreHTTP()
    try:
        fixture.setUp()
        from awqm.hang_investigation import HangInvestigationManager
        manager=HangInvestigationManager(fixture.state,data_root=fixture.data)
        incident=manager.register_manual_report(physical_ap_id="history-fixture",ap_name="history-fixture",
            owner_wlc_id="fixture-wlc",symptom_type="ap_drop",channel="operator",note="non-exportable note")
        job=manager.approve_and_queue(incident["incident_id"],physical_ap_id="history-fixture",
            ap_name="history-fixture",owner_wlc_id="fixture-wlc")
        manager.complete_investigation(job["job_id"],state="COMPLETED")
        fixture.make_owned_point()
        manager.register_manual_report(physical_ap_id="current-fixture",ap_name="current-fixture",
            owner_wlc_id="fixture-wlc",symptom_type="ap_drop",channel="operator")

        with sync_playwright() as pw, pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page=browser.new_page()
            page.goto(f"http://127.0.0.1:{fixture.server.server_port}/#settings=fixture")
            data(page)
            panel=page.locator("#desktop-restore-review")
            point=(datetime.now(timezone(timedelta(hours=9)))+timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
            panel.get_by_label("이 시각까지 생성된 백업 찾기 (한국 시간)").fill(point)
            panel.get_by_role("button",name="검증된 백업 시점 확인").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("복원 위치를 선택하고 범위를 미리보세요.")
            expect(panel.get_by_role("status",name="시점 복원 상태").locator("strong")).to_contain_text("실제 복원 시점")
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("이 시점 읽기 전용 AP 통신 정지 의심 이력: 사건 1건, 종료 조사 1건")
            panel.get_by_text("선택한 백업의 읽기 전용 AP 통신 정지 의심 이력 (최근 사건·종료 조사 각 최대 20개)",exact=True).click()
            expect(panel.get_by_text("익명 역사 자료입니다.",exact=False)).to_be_visible()
            expect(panel.locator("details[open]").get_by_text("조사 1 / 사건 1 · 완료",exact=False)).to_be_visible()
            panel.get_by_label("새 복원 위치의 빈 폴더").fill(r"E:\restore")
            panel.get_by_role("button",name="복원 범위 미리보기").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("기존 원본은 보존됩니다.")
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("현재 조사·승인 기록은 유지됩니다.")
            expect(panel.get_by_role("status",name="시점 복원 상태").locator("strong")).to_contain_text("실제 복원 시점")
            assert list(fixture.target.iterdir())==[]
            page.once("dialog",lambda d:d.dismiss())
            panel.get_by_role("button",name="이번만 복원 승인").click()
            assert list(fixture.target.iterdir())==[]
            page.once("dialog",lambda d:d.accept())
            panel.get_by_role("button",name="이번만 복원 승인").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("트레이에서 ‘AWQM 종료’를 선택한 뒤 다시 실행하세요.",timeout=15000)
            assert resolve_runtime_storage_locations(fixture.state,owner="desktop").collection==fixture.target/"AWQM-data"
            assert (fixture.target/"AWQM-data"/"core.db").read_bytes()==(fixture.bound/"core.db").read_bytes()
            assert (fixture.data/"core.db").is_file()
            archive=fixture.target/"AWQM-data"/"investigation-history-v1.db"
            assert archive.read_bytes()==(fixture.bound/archive.name).read_bytes()
            assert (fixture.target/"AWQM-data"/manager.db_path.name).read_bytes()==manager.db_path.read_bytes()
            page.close()
            fixture.restart()
            page=browser.new_page()
            page.goto(f"http://127.0.0.1:{fixture.server.server_port}/#settings=fixture")
            data(page)
            panel=page.locator("#desktop-restore-review")
            panel.get_by_label("이 시각까지 생성된 백업 찾기 (한국 시간)").fill(point)
            panel.get_by_role("button",name="검증된 백업 시점 확인").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("현재 보유한 복원 이력(읽기 전용)")
            panel.get_by_text("현재 복원된 읽기 전용 AP 통신 정지 의심 이력 (최근 사건·종료 조사 각 최대 20개)",exact=True).click()
            expect(panel.locator("details[open]").get_by_text("조사 1 / 사건 1 · 완료",exact=False)).to_be_visible()
            panel.get_by_role("button",name="이전 수집 원본 되돌리기 검토").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("확인된 이전 수집 원본")
            page.once("dialog",lambda d:d.dismiss())
            panel.get_by_role("button",name="이번만 되돌리기 승인").click()
            assert resolve_runtime_storage_locations(fixture.state,owner="desktop").collection==fixture.target/"AWQM-data"
            page.once("dialog",lambda d:d.accept())
            panel.get_by_role("button",name="이번만 되돌리기 승인").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("검증된 이전 수집 원본을 다시 선택했습니다.",timeout=15000)
            assert resolve_runtime_storage_locations(fixture.state,owner="desktop").collection==fixture.data
            assert (fixture.target/"AWQM-data"/"core.db").is_file()
    finally:
        fixture.doCleanups()
    print("desktop restore activation: Chromium, real confirmation dismiss/accept, exact immutable copy, explicit retained-original rollback, no automatic restart")


if __name__=="__main__":
    main()
    verify_bound_confirm()
