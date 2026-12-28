"""Desktop reset destination UI smoke with local HTTP and a mocked Windows probe."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os

from playwright.sync_api import expect, sync_playwright

from awqm.desktop_reset_backup_review import DesktopResetBackupReview
from awqm.windows_reset_backup import WindowsResetBackupReceipt, WindowsResetBackupReview
from tools.desktop_http_fixture import server
from tools.settings_backup_status_browser import data


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        with server(Path(tmp)/"AWQM"/"desktop") as (url,key,devices):
            ops=devices.operations
            root=Path(tmp).resolve()/"reset-preview"/"AWQM"/"desktop"
            directory=root/"data"
            directory.mkdir(parents=True,exist_ok=True)
            raw=directory/"radio_5m_202612.db"
            raw.write_bytes(b"fixture only")
            from awqm.uninstall_scope import plan_owned_files
            original_inventory=plan_owned_files(root,"desktop")
            assert original_inventory.owned==(raw.relative_to(root).as_posix(),)
            # Keep unrelated settings audit/control reads in the live fixture;
            # only reset review uses this frozen synthetic snapshot.
            from awqm.data_reset_journal import _root as checked_root
            live_root=ops.root
            def fixture_reset_root(candidate,scope):
                return checked_root(root if candidate==live_root and scope=="desktop" else candidate,scope)
            calls=[]; backup_calls=[]
            def mock_probe(plan,destination,*,authorized):
                assert authorized() is True
                calls.append(destination)
                return WindowsResetBackupReview(plan.signature,"S-1-5-21-1",(1,2),destination,(3,4),"f"*32)
            def mock_writer(plan,review,*,authorized):
                assert authorized() is True
                backup_calls.append(review)
                return WindowsResetBackupReceipt(review,(3,5),(3,6),(("fixture",),))
            with (patch("awqm.data_reset_journal._root",side_effect=fixture_reset_root),
                  patch.object(ops,"_reset_backup_review",DesktopResetBackupReview(probe=mock_probe,writer=mock_writer)),
                  patch.object(ops,"_reset_runtime_idle",return_value=True),
                  patch("awqm.data_reset_quiescence._is_windows",return_value=True),
                  patch("awqm.data_reset_quiescence._native_scope_root",return_value=root),
                  pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
                page=browser.new_page();page.goto(url+"#settings="+key);data(page)
                expect(page.locator("#settings-storage-details > summary")).to_have_text("저장 공간·보존 기간·날짜별 이력 삭제")
                expect(page.locator("#settings-reset-primary > summary")).to_have_text("수집 이력 또는 전체 설정 초기화")
                page.locator("#settings-reset-primary > summary").click()
                panel=page.locator("#desktop-reset-review")
                panel.get_by_label("초기화 범위").select_option("history")
                panel.get_by_label("백업 여부").select_option(label="백업 가능한 항목 확인 후 초기화")
                panel.get_by_role("button",name="초기화 미리보기").click()
                dialog=page.get_by_role("dialog",name="초기화 범위 확인")
                assert plan_owned_files(root,"desktop")==original_inventory, "Reset snapshot was changed by unrelated fixture requests"
                expect(dialog).to_contain_text("월별 Radio 집계 1개")
                expect(dialog.get_by_role("button",name="백업 파일만 만들기")).to_be_disabled()
                dialog.get_by_label("사용자가 선택한 백업 폴더").fill(r"D:\fixture\approved")
                dialog.get_by_role("button",name="선택한 저장 위치 확인").click()
                expect(dialog.get_by_text("로컬 전용 백업 폴더를 확인했습니다.",exact=False)).to_be_visible()
                dialog.get_by_role("checkbox").check()
                dialog.get_by_role("button",name="백업 파일만 만들기").click()
                expect(dialog.get_by_text("초기화하거나 삭제하지 않았습니다.",exact=False)).to_be_visible()
                expect(dialog.get_by_role("button",name="종료 시 초기화 예약")).to_have_count(0)
                dialog.get_by_role("button",name="취소").click()
                assert len(calls)==2 and len(backup_calls)==1 and raw.read_bytes()==b"fixture only"
                assert plan_owned_files(root,"desktop")==original_inventory, "Reset snapshot inventory changed during UI-only review"
                assert not (root/".awqm-reset-pending.json").exists()
    print("desktop-reset-backup-review: Chromium+loopback passed, mock backup-only job, no reset or deletion")


if __name__=="__main__":
    main()
