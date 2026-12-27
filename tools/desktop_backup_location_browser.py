"""Actual Chromium backup location migration using a synthetic stopped fixture."""
from contextlib import contextmanager,nullcontext
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect,sync_playwright

from awqm.desktop_backup_location import DesktopBackupLocation
from awqm.maintenance import verified_backup
from awqm.operations_capacity import Capacity
from awqm.storage import Store
from awqm.storage_locations import resolve_runtime_storage_locations
from tools.desktop_http_fixture import server
from tools.settings_backup_status_browser import data


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        temp=Path(tmp).resolve()
        state=temp/"storage fixture"
        target=temp/"tested destination"
        target.mkdir()
        usage=lambda _:SimpleNamespace(total=10**12,free=10**11)
        old=state/"backup"/("manual-"+"a"*32)
        with Store(state/"data",mode="diagnostic") as store:
            verified_backup(store,old,usage=usage)
        original={p.name:p.read_bytes() for p in old.iterdir()}
        @contextmanager
        def fixture_guard(root,authorized,quiescent):
            assert root==state and authorized() and quiescent()
            yield lambda:authorized() and quiescent()
        flow=DesktopBackupLocation(state,guard=fixture_guard,
            target_guard=lambda path,allowed:nullcontext(allowed),usage=usage)
        with server(state) as (url,key,devices):
            ops=devices.operations
            capacity=Capacity(state/"data",backup_root=state/"backup",backup_selection=ops._backup_capacity_selection,
                usage=lambda p:SimpleNamespace(total=10**12,free=120*10**9 if target in p.parents else 250*10**9))
            with (patch.object(ops,"_backup_location",flow),patch.object(ops,"capacity",capacity),
                  patch("awqm.desktop_operations.parse_windows_backup_target",return_value=target),
                  pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                data(page)
                panel=page.locator("#desktop-backup-location")
                expect(panel).to_contain_text("수집 데이터: "+str(state/"data"))
                expect(panel).to_contain_text("현재 실행 기준 선택 위치 사용")
                storage=page.locator("#desktop-storage")
                expect(storage.get_by_text("백업 볼륨",exact=True).locator("xpath=following-sibling::*[1]")).to_contain_text("250 GB")
                panel.get_by_label("새 백업 위치의 빈 폴더").fill(r"E:\fixture\protected")
                page.once("dialog",lambda dialog:dialog.dismiss())
                page.locator("#settings-tab-collection").click()
                expect(panel).to_be_visible()
                expect(panel.get_by_label("새 백업 위치의 빈 폴더")).to_have_value(r"E:\fixture\protected")
                panel.get_by_role("button",name="백업 위치 미리보기").click()
                expect(panel).to_contain_text("검증된 백업 1개")
                panel.get_by_role("button",name="위치 변경 취소").click()
                expect(panel.get_by_label("새 백업 위치의 빈 폴더")).to_have_value("")
                expect(panel).not_to_have_attribute("data-settings-dirty","true")
                panel.get_by_label("새 백업 위치의 빈 폴더").fill(r"E:\fixture\protected")
                panel.get_by_role("button",name="백업 위치 미리보기").click()
                expect(panel).to_contain_text("검증된 백업 1개")
                assert list(target.iterdir())==[]
                panel.get_by_role("button",name="이번만 백업 복사 및 위치 변경").click()
                expect(panel.get_by_role("status")).to_contain_text("검증 후 백업 위치를 선택했습니다.")
                expect(panel).to_contain_text("앱을 다시 열어야 백업에 적용됩니다")
                expect(panel).not_to_have_attribute("data-settings-dirty","true")
                expect(panel).not_to_have_attribute("data-settings-saving","true")
                expect(storage.get_by_text("백업 볼륨",exact=True).locator("xpath=following-sibling::*[1]")).to_contain_text("120 GB")
                actual=resolve_runtime_storage_locations(state,owner="desktop")
                assert actual.collection==state/"data" and actual.backup==target/"AWQM-backup"
                assert {p.name:p.read_bytes() for p in old.iterdir()}==original
                assert {p.name:p.read_bytes() for p in (actual.backup/old.name).iterdir()}==original
                failed_target=temp/"failed destination"
                failed_target.mkdir()
                with (patch("awqm.desktop_operations.parse_windows_backup_target",return_value=failed_target),
                      patch("awqm.desktop_backup_location.stage_closed_backup",side_effect=OSError("fixture copy blocked"))):
                    panel.get_by_label("새 백업 위치의 빈 폴더").fill(r"F:\fixture\protected")
                    panel.get_by_role("button",name="백업 위치 미리보기").click()
                    expect(panel).to_contain_text("검증된 백업 1개")
                    panel.get_by_role("button",name="이번만 백업 복사 및 위치 변경").click()
                    expect(panel.get_by_role("status")).to_contain_text("복사 또는 검증을 완료하지 못했습니다.")
                assert list(failed_target.iterdir())==[]
                assert resolve_runtime_storage_locations(state,owner="desktop")==actual
                held=temp/"temporarily disconnected backup"
                actual.backup.rename(held)
                try:
                    page.reload()
                    data(page)
                    expect(panel).to_contain_text("백업 데이터: "+str(actual.backup))
                    expect(panel).to_contain_text("선택한 볼륨 사용 불가 (이전 위치로 돌아가지 않음)")
                    expect(storage.get_by_text("백업 볼륨",exact=True).locator(
                        "xpath=following-sibling::*[1]")).to_have_text("측정할 수 없음")
                finally:
                    held.rename(actual.backup)
                assert not devices.monitor.requests
        # A fresh Desktop process/model regards the persisted verified selection
        # as its startup selection, still without starting a collector/backup.
        with server(state) as (_, _, reopened):
            code,value=reopened.operations._desktop_backup_location({"source":"/api/operations/backup-location"},
                "fixture",lambda:None)
            assert code==200 and value["activation"]=="current_startup_selection" and not value["restart_required"]
            assert value["backup"]==str(actual.backup)
    print("desktop backup location: Chromium/loopback, verified move, failed move, offline target, restart admission")


if __name__=="__main__":
    main()
