"""Synthetic X01 integrated preference/note/pin/private bookmark account handoff."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
from urllib.parse import urlsplit, parse_qs
import os
from playwright.sync_api import expect, sync_playwright
from tools.ui3_routes import open_all_ap
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login, submit_form
from tools.ui3_wlc_scope_tabs import synthetic_view
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_ap_mode, open_ap_equipment
from awqm.user_interests import UserInterests

MEMO="PRIVATE-X01-SYNTHETIC-NOTE"
def start(page):
    page.set_default_timeout(8000)
    second=page.locator("#wlc-quick-scope").get_by_role("button",name="WLC-2",exact=True)
    second.click()
    expect(second).to_have_attribute("aria-pressed","true")
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    row=page.locator('table[data-column-schema="obs-ap"] tbody tr').filter(has_text="TEST-SECOND-AP")
    expect(row).to_have_count(1)
    return row

def row_now(page):
    row=page.locator('table[data-column-schema="obs-ap"] tbody tr').filter(has_text="TEST-SECOND-AP")
    expect(row).to_have_count(1)
    expect(page.locator('table[data-column-schema="obs-ap"] tbody tr')).to_have_count(1)
    return row

def install_legacy_note(row):
    page=row.page
    badge=row.locator('[data-note-kind="ap"]')
    stable,legacy=badge.get_attribute("data-operator-ap-note"),badge.get_attribute("data-legacy-note")
    assert len(stable)==len(legacy)==32 and stable!=legacy
    keys=page.evaluate("()=>Object.keys(localStorage).filter(k=>k.startsWith('awqm_ap_notes_v1-'))")
    # Existing note-store keys may not exist yet; derive from current active
    # view preference only after the user explicitly changes theme.
    if not keys:
        keys=page.evaluate("()=>Object.keys(localStorage).filter(k=>k.startsWith('awqm_ui_prefs_v1-')).map(k=>k.replace('awqm_ui_prefs_v1-','awqm_ap_notes_v1-'))")
    assert len(keys)==1
    page.evaluate("([k,id,v])=>localStorage.setItem(k,JSON.stringify({[id]:v}))",[keys[0],legacy,MEMO])
    return stable,legacy

def note(row):
    row.get_by_role("button",name="TEST-SECOND-AP",exact=True).click()
    open_ap_equipment(row.page)
    form=row.page.locator("#detail .operator-ap-note-editor")
    expect(form.get_by_role("textbox")).to_have_value(MEMO)
    form.get_by_role("textbox").press("Enter")
    expect(form.get_by_role("status")).to_have_text("이 브라우저에 저장했어요.")
    row.page.locator("#detail").get_by_role("button",name="닫기",exact=True).click()
    expect(row.page.locator("#detail")).to_be_hidden()

def assert_private(page, saved):
    frag=parse_qs(urlsplit(saved).fragment)
    if "settings" in frag:
        assert set(frag)=={"settings","bm"}
    else:
        assert frag.get("bookmark")==["1"] and len(frag.get("wlc",[""])[0])==32
    assert "WLC-2" not in saved and MEMO not in saved
    assert "192.0.2.2" not in saved
    assert "fixture:02:00:00:00:00:02" not in saved

def choose_light(page):
    theme=page.locator("#theme-toggle")
    if theme.get_attribute("data-effective-theme")!="light":
        theme.click()
    expect(theme).to_have_attribute("data-effective-theme","light")
    # Resolve the preference write by its browser state, then exercise the
    # persistent value after reload; never store sample credentials or keys.
    expect(page.locator("html")).to_have_attribute("data-theme","light")

def assert_saved(page):
    expect(page.locator("#theme-toggle")).to_have_attribute("data-effective-theme","light")
    expect(page.locator("#scope-summary")).to_contain_text("WLC 한정 WLC-2")
    r=row_now(page)
    expect(r.locator(".operator-ap-pin")).to_have_attribute("aria-pressed","true")
    expect(r.locator('[data-note-kind="ap"]')).to_have_attribute("title",MEMO)
    return r

def journey(page):
    choose_light(page)
    row=start(page)
    pin=row.locator(".operator-ap-pin")
    pin.click()
    expect(pin).to_have_attribute("aria-pressed","true")
    stable,legacy=install_legacy_note(row)
    saved=page.url
    assert_private(page,saved)
    page.reload()
    row=row_now(page)
    note(row)
    page.reload()
    assert_saved(page)
    return saved, stable, legacy

def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp);view=synthetic_view(root/"records")
        with server(root/"desktop") as (base,token,devices),pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            with devices.profiles._database() as db:
                for i in (1,2):
                    db.execute("INSERT INTO ssh_host_keys VALUES (?,22,?)",(f"192.0.2.{i}","SHA256:"+"A"*43))
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":1366,"height":768})
                transmitted=[]
                page.on("request",lambda req:transmitted.append(req.post_data or ""))
                page.goto(base+"#settings="+token)
                saved,stable,legacy=journey(page)
                assert all(MEMO not in x for x in transmitted)
                assert not devices.monitor.requests
                assert_saved(page)
                print("Desktop: legacy note promotion, pin, light theme and opaque scoped link retained; zero collector requests",flush=True)
        targets=tuple(SimpleNamespace(id=f"WLC-{i}",ip=f"192.0.2.{i}") for i in (1,2))
        interests=UserInterests(root/"interests.db")
        with service_fixture(root/"service",view,interests=interests,service_targets=targets,
                            wlc_note_proofs={t.id:"verified-"+t.id for t in targets}) as (url,cert),pw.chromium.launch(
          executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            ctx=browser.new_context();page=ctx.new_page()
            sent=[]
            ctx.on("request",lambda req:sent.append(req.post_data or ""))
            login(page,url,"operator")
            saved,stable,legacy=journey(page)
            assert all(MEMO not in x for x in sent)
            assert interests.list("fixture-operator",view)["total"]==1
            submit_form(page,url,"/auth/logout",page.get_by_role("button",name="로그아웃",exact=True))
            expect(page.locator('input[name="username"]')).to_be_visible()
            page.close();page=ctx.new_page()
            login(page,url,"operator","#"+urlsplit(saved).fragment)
            assert_saved(page)
            submit_form(page,url,"/auth/logout",page.get_by_role("button",name="로그아웃",exact=True))
            page.close();page=ctx.new_page()
            login(page,url,"admin","#"+urlsplit(saved).fragment)
            expect(page.locator("#scope-note")).to_contain_text("저장된 WLC를 복원할 수 없습니다")
            assert interests.list("fixture-admin",view)["total"]==0
            assert MEMO not in page.locator("body").inner_text()
            assert all(MEMO not in x for x in sent)
            print("Service: logout/relogin same-account restoration; other account private bookmark/pin/note isolated",flush=True)
if __name__=="__main__":main()
