"""Actual loopback Desktop review with real verified backups and no activation."""
from datetime import datetime, timezone
import json
import os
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
            field=panel.get_by_label("희망 복원 시각 (한국 시간)")
            review=panel.get_by_role("button",name="검증된 백업 시점 확인")
            outcome=panel.get_by_role("status",name="시점 복원 상태")
            field.fill("2026-12-22T18:30")
            review.click()
            expect(outcome).to_contain_text("요청보다 90분 이전")
            expect(outcome).to_contain_text("제한 보호본 1개 · 확인 실패 1개")
            expect(panel.get_by_role("button",name="복원 실행")).to_have_count(0)
            field.fill("2026-12-22T16:00")
            review.click()
            expect(outcome).to_contain_text("요청 시각 이전에 확인된 전체 관측 이력 백업이 없습니다.")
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
        fixture.make_owned_point()
        with sync_playwright() as pw, pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            page=browser.new_page()
            page.goto(f"http://127.0.0.1:{fixture.server.server_port}/#settings=fixture")
            data(page)
            panel=page.locator("#desktop-restore-review")
            point=(datetime.now(timezone(timedelta(hours=9)))+timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
            panel.get_by_label("희망 복원 시각 (한국 시간)").fill(point)
            panel.get_by_role("button",name="검증된 백업 시점 확인").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("복원 위치를 선택하고 범위를 미리보세요.")
            panel.get_by_label("새 복원 위치의 빈 폴더").fill(r"E:\restore")
            panel.get_by_role("button",name="복원 범위 미리보기").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("기존 원본은 보존됩니다.")
            assert list(fixture.target.iterdir())==[]
            page.once("dialog",lambda d:d.dismiss())
            panel.get_by_role("button",name="이번만 복원 승인").click()
            assert list(fixture.target.iterdir())==[]
            page.once("dialog",lambda d:d.accept())
            panel.get_by_role("button",name="이번만 복원 승인").click()
            expect(panel.get_by_role("status",name="시점 복원 상태")).to_contain_text("AWQM을 닫고 다시 시작하세요.",timeout=15000)
            assert resolve_runtime_storage_locations(fixture.state,owner="desktop").collection==fixture.target/"AWQM-data"
            assert (fixture.target/"AWQM-data"/"core.db").read_bytes()==(fixture.bound/"core.db").read_bytes()
            assert (fixture.data/"core.db").is_file()
            page.close()
            fixture.restart()
            page=browser.new_page()
            page.goto(f"http://127.0.0.1:{fixture.server.server_port}/#settings=fixture")
            data(page)
            panel=page.locator("#desktop-restore-review")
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
