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
        with server(temp/"desktop") as (url,key,devices):
            ops=devices.operations
            with (patch.object(ops,"_backup_location",flow),
                  patch("awqm.desktop_operations.parse_windows_backup_target",return_value=target),
                  pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                data(page)
                panel=page.locator("#desktop-backup-location")
                expect(panel).to_contain_text("수집 데이터: "+str(state/"data"))
                panel.get_by_label("새 백업 위치의 빈 폴더").fill(r"E:\fixture\protected")
                panel.get_by_role("button",name="백업 위치 미리보기").click()
                expect(panel).to_contain_text("검증된 백업 1개")
                assert list(target.iterdir())==[]
                panel.get_by_role("button",name="이번만 백업 복사 및 위치 변경").click()
                expect(panel.get_by_role("status")).to_contain_text("검증 후 백업 위치를 변경했습니다.")
                actual=resolve_runtime_storage_locations(state,owner="desktop")
                assert actual.collection==state/"data" and actual.backup==target/"AWQM-backup"
                assert {p.name:p.read_bytes() for p in old.iterdir()}==original
                assert {p.name:p.read_bytes() for p in (actual.backup/old.name).iterdir()}==original
                assert not devices.monitor.requests
    print("desktop backup location: actual Chromium/loopback, verified copy, unchanged source and collection")


if __name__=="__main__":
    main()
