"""Real Chromium + loopback, V3 candidate gate fixture only; never deletes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
from playwright.sync_api import expect,sync_playwright
from awqm.desktop_reset_backup_review import DesktopResetBackupReview
from awqm.desktop_reset_handoff import DesktopResetHandoff
from awqm.windows_reset_backup import WindowsResetBackupReceipt,WindowsResetBackupReview
from tools.desktop_http_fixture import server
from tools.settings_backup_status_browser import data


def exercise(mode):
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        with server(Path(tmp)/"AWQM"/"desktop") as (url,key,devices):
            ops=devices.operations;root=Path(tmp).resolve()/"reset-preview"/"AWQM"/"desktop"
            (root/"data").mkdir(parents=True);(root/"secrets").mkdir()
            radio=root/"data/radio_5m_202612.db";radio.write_bytes(b"fixture only")
            core=root/"data/core.db";core.write_bytes(b"not exported")
            secret=root/"secrets/control-cred-desktop.json";secret.write_bytes(b"synthetic secret")
            original={p:p.read_bytes() for p in (radio,core,secret)}
            from awqm.uninstall_scope import plan_owned_files
            original_inventory=plan_owned_files(root,"desktop")
            assert set(original_inventory.owned)=={p.relative_to(root).as_posix() for p in original}
            # Only the reset fixture scope uses this snapshot. Keep ordinary
            # Web audit/control reads and their ephemeral SQLite sidecars in
            # the running synthetic profile; the candidate test intentionally
            # reviews a frozen inventory, not that live application root.
            from awqm.data_reset_journal import _root as checked_root
            live_root=ops.root
            def fixture_reset_root(candidate,scope):
                return checked_root(root if candidate==live_root and scope=="desktop" else candidate,scope)
            def probe(plan,destination,*,authorized,partial_coverage=None):
                assert authorized() and partial_coverage is not None
                return WindowsResetBackupReview(plan.signature,"S-1-5-21-1",(1,2),destination,(3,4),"f"*32,partial_coverage)
            def writer(plan,review,*,authorized):
                assert authorized()
                return WindowsResetBackupReceipt(review,(3,5),(3,6),tuple(("fixture",) for _ in review.partial_coverage.selected))
            controller=DesktopResetBackupReview(probe=probe,writer=writer,verify=lambda plan,review,receipt,**kw:receipt)
            handoff=DesktopResetHandoff(partial_enabled=True)
            with (patch("awqm.data_reset_journal._root",side_effect=fixture_reset_root),
                  patch.object(ops,"_reset_backup_review",controller),
                  patch.object(ops,"reset_handoff",handoff),patch.object(ops,"_reset_runtime_idle",return_value=True),
                  patch("awqm.data_reset_quiescence._is_windows",return_value=True),
                  patch("awqm.data_reset_quiescence._native_scope_root",return_value=root),
                  patch("awqm.desktop_reset_handoff.current_sid",return_value="S-1-5-21-1"),
                  patch("awqm.windows_partial_reset_coordinator.run_partial_reset_candidate") as runner,
                  pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
                page=browser.new_page();page.goto(url+"#settings="+key);data(page)
                panel=page.locator("#desktop-reset-review")
                disclosure=page.locator("#settings-reset-primary > summary")
                if not panel.is_visible() and disclosure.is_visible():disclosure.click()
                panel.get_by_label("초기화 범위").select_option(mode.value);panel.get_by_label("백업 여부").select_option("yes")
                panel.get_by_role("button",name="초기화 미리보기").click()
                dialog=page.get_by_role("dialog",name="초기화 범위 확인")
                # The server and this oracle inspect the same isolated inventory.
                # Wait for the first read to finish before opening the second,
                # even on Windows runners with slow filesystem checks.
                expect(panel).to_contain_text("미리보기 확인 완료", timeout=15000)
                expect(dialog).to_be_visible()
                from awqm.data_reset import preview
                from awqm.reset_backup_logical import review_reset_backup_coverage
                assert plan_owned_files(root,"desktop")==original_inventory, "Reset snapshot was changed by unrelated fixture requests"
                coverage=review_reset_backup_coverage(preview(root,"desktop",mode))
                omitted=coverage.omissions
                if mode.value=="history":
                    assert len(coverage.review_only)==1 and not coverage.credentials and not coverage.unsupported
                else:
                    assert omitted>=2
                phrase="수집 이력 초기화" if mode.value=="history" else "전체 초기화"
                limits=dialog.locator("[data-reset-backup-limits]")
                expect(limits).to_be_visible()
                review_text=dialog.inner_text()
                assert review_text.index("이 백업에서 원본을 복원할 수 없는 항목") < review_text.index("삭제할 파일")
                expect(limits).to_contain_text(f"계정 정보가 들어 있을 수 있어 제외 {len(coverage.credentials)}개")
                expect(dialog).to_contain_text(f"복원 미지원 {len(coverage.unsupported)}개")
                expect(dialog).to_contain_text(f"확인용 요약만 저장 {len(coverage.review_only)}개")
                final_label=(f"별도 최종 승인: 제외되거나 요약만 저장된 {omitted}개 항목의 원본은 초기화 후 이 백업에서 복원할 수 없음을 확인합니다" if coverage.review_only else f"별도 최종 승인: 제외된 {omitted}개 항목은 이 백업에서 복원할 수 없음을 확인합니다")
                final=dialog.get_by_label(final_label,exact=True)
                queue=dialog.get_by_role("button",name="종료 시 초기화 예약")
                expect(final).to_be_disabled();expect(queue).to_be_disabled()
                dialog.get_by_label("사용자가 선택한 백업 폴더").fill(r"D:\fixture\approved")
                dialog.get_by_role("button",name="선택한 저장 위치 확인").click()
                expect(dialog.get_by_text("로컬 전용 백업 폴더를 확인했습니다.",exact=False)).to_be_visible()
                dialog.get_by_label("이 위치와 표시된 백업 범위를 확인했습니다").check()
                create=dialog.get_by_role("button",name="선택된 일부 백업 파일만 만들기")
                expect(create).to_be_disabled()
                first_label=("제외되거나 요약만 저장된 항목의 원본은 복원할 수 없습니다. 지금은 백업 파일만 만듭니다." if coverage.review_only else "제외된 항목은 이 백업에서 복원할 수 없습니다. 지금은 백업 파일만 만듭니다.")
                dialog.get_by_label(first_label,exact=True).check();create.click()
                expect(dialog).to_contain_text("일부 백업 검증 완료")
                if coverage.review_only:
                    expect(dialog).to_contain_text("제외되거나 요약만 저장된 항목의 원본은 복원할 수 없습니다. 아직 초기화하지 않았습니다.")
                expect(final).to_be_enabled();expect(final).not_to_be_checked();expect(queue).to_be_disabled()
                dialog.get_by_label(f"확인 문구 입력: {phrase}").fill(phrase)
                expect(queue).to_be_disabled();assert not handoff.needs_drained_exit();runner.assert_not_called()
                final.check();expect(queue).to_be_enabled();queue.click()
                expect(dialog).to_have_count(0)
                expect(panel.get_by_role("button",name="초기화 예약 취소")).to_be_visible()
                runner.assert_not_called()
                panel.get_by_role("button",name="초기화 예약 취소").click()
                expect(panel).to_contain_text("초기화 예약 취소 · 데이터 변경 없음")
                handoff.explicit_exit();assert handoff.finish(drained=True) is None;runner.assert_not_called()
                assert plan_owned_files(root,"desktop")==original_inventory, "Reset snapshot inventory changed during UI-only review"
                assert {p:p.read_bytes() for p in original}==original
                assert not (root/".awqm-reset-pending.json").exists()
    print(f"Partial V3 {mode.value} candidate browser: omitted counts, independent first/final consent, queue/revoke; original bytes unchanged")

def main():
    from awqm.data_reset import Mode
    for mode in (Mode.HISTORY,Mode.FULL):
        exercise(mode)


if __name__=="__main__":main()
