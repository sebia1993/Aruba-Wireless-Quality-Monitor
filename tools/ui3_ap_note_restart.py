"""Synthetic AP note persistence across a new diagnostic publication view."""
from tools.ui3_routes import open_ap_equipment
from tools.ui3_routes import open_all_ap, open_ap_mode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.ui3_wlc_scope_tabs import synthetic_view


def open_list(page):
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    row = page.locator('table[data-column-schema="obs-ap"] tbody tr').filter(has_text="TEST-FIRST-AP")
    expect(row).to_have_count(1)
    return row


def note_editor(row):
    row.get_by_role("button",name="TEST-FIRST-AP",exact=True).click()
    open_ap_equipment(row.page)
    return row.page.locator("#detail .operator-ap-note-editor")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = [synthetic_view(root/"first")]
        with server(root/"desktop") as (url, token, devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            with patch.object(devices.operations.diagnostics,"view",side_effect=lambda:view[0]):
                page=browser.new_page(viewport={"width":390,"height":840},has_touch=True)
                page.goto(url+"#settings="+token)
                row=open_list(page)
                badge=row.locator('[data-note-kind="ap"]')
                stable, legacy=badge.get_attribute("data-operator-ap-note"),badge.get_attribute("data-legacy-note")
                assert len(stable)==len(legacy)==32 and stable!=legacy
                key="awqm_ap_notes_v1-desktop"
                page.evaluate("([k,id])=>localStorage.setItem(k,JSON.stringify({[id]:'기존 합성 메모'}))",[key,legacy])
                page.reload()
                row=open_list(page)
                form=note_editor(row)
                memo=form.get_by_role("textbox")
                expect(memo).to_have_value("기존 합성 메모")
                memo.press("Enter")
                expect(form.get_by_role("status")).to_have_text("이 브라우저에 저장했어요.")
                assert page.evaluate("k=>JSON.parse(localStorage.getItem(k))", key)=={stable:"기존 합성 메모"}
                view[0]=synthetic_view(root/"replacement")
                page.reload()
                row=open_list(page)
                badge=row.locator('[data-note-kind="ap"]')
                expect(badge).to_have_attribute("data-operator-ap-note",stable)
                assert badge.get_attribute("data-legacy-note")!=legacy
                expect(badge).to_have_attribute("title","기존 합성 메모")
                expect(page.locator('table[data-column-schema="obs-ap"] [data-note-kind="ap"]:visible')).to_have_count(1)
                form=note_editor(row)
                expect(form.get_by_role("textbox")).to_have_value("기존 합성 메모")
                form.get_by_role("button",name="메모 지우기").click()
                expect(form.get_by_role("status")).to_have_text("메모를 지웠어요.")
                assert page.evaluate("k=>JSON.parse(localStorage.getItem(k))", key)=={}
                undo=form.get_by_role("button",name="메모 지우기 실행 취소",exact=True)
                expect(undo).to_be_visible()
                undo.click()
                expect(form.get_by_role("status")).to_have_text("지운 메모를 되돌렸어요.")
                expect(form.get_by_role("textbox")).to_have_value("기존 합성 메모")
                assert page.evaluate("k=>JSON.parse(localStorage.getItem(k))", key)=={stable:"기존 합성 메모"}
                form.get_by_role("button",name="메모 지우기").click()
                expect(undo).to_be_visible()
                page.evaluate("([k,id])=>localStorage.setItem(k,JSON.stringify({[id]:'다른 탭 메모'}))",[key,stable])
                undo.click()
                expect(form.get_by_role("status")).to_contain_text("다른 창")
                assert page.evaluate("k=>JSON.parse(localStorage.getItem(k))", key)=={stable:"다른 탭 메모"}
                form.get_by_role("button",name="메모 지우기").click()
                expect(undo).to_be_visible()
                expect(undo).to_have_count(0, timeout=6000)
                assert page.evaluate("k=>JSON.parse(localStorage.getItem(k))", key)=={}
                assert not devices.monitor.requests
        print("Synthetic AP view replacement: exact legacy promotion, note persisted, no cross-AP leak, clear PASS")


if __name__=="__main__":
    main()
