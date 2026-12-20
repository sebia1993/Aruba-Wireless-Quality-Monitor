"""Loopback-only operator WLC notes in Desktop and protected Service."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view
from tools.ui3_routes import open_wlc_card


def open_note(page, slot="WLC-1"):
    drawer = open_wlc_card(page, slot)
    expect(drawer.locator(".operator-wlc-pin")).to_be_visible()
    summary = drawer.locator("summary").filter(has_text="WLC 메모")
    if summary.count():
        summary.click()
    return page.locator("#operator-wlc-note-editor")


def verify(page):
    page.set_default_timeout(6500)
    form = open_note(page)
    box = form.get_by_role("textbox")
    expect(box).to_have_attribute("maxlength", "120")
    expect(box).to_have_value("")
    box.fill("합성 테스트 메모")
    box.press("Tab")
    expect(form.get_by_role("status")).not_to_contain_text("저장했어요")
    form.get_by_role("button", name="메모 저장").click()
    expect(form.get_by_role("status")).to_have_text("이 브라우저에 저장했어요.")
    raw = page.evaluate("Object.entries(localStorage).filter(([k])=>k.startsWith('awqm_wlc_notes_v1-'))")
    assert len(raw) == 1 and "192.0.2." not in str(raw) and "synthetic-key" not in str(raw)
    expect(page.locator('#detailBody [data-note-kind="wlc"]:visible')).to_have_count(1)
    page.keyboard.press("Escape")
    page.reload()
    form = open_note(page)
    expect(form.get_by_role("textbox")).to_have_value("합성 테스트 메모")
    saved_ref,=page.evaluate("(key)=>Object.keys(JSON.parse(localStorage.getItem(key)))",raw[0][0])
    proof=page.evaluate("""async () => {
      const path="/api/settings/note-identities";
      const local=window.AwqmUnified.desktop;
      const fetchProof=(kind)=>{const url=path+"?kind="+kind;
        return local?window.AwqmUnified.localResponse(url):
          fetch(url,{headers:{"X-AWQM-View":document.body.dataset.sessionView}});
      };
      const wlc=await fetchProof("wlc"), ap=await fetchProof("ap"), pins=await fetchProof("wlc-pins"), invalid=await fetchProof("unknown");
      const anonymous=await fetch(path+"?kind=wlc");
      return {status:wlc.status,cache:wlc.headers.get("cache-control"),wlc:await wlc.json(),
        ap:await ap.json(),pins:await pins.json(),invalid:invalid.status,anonymous:anonymous.status};
    }""")
    assert proof["status"]==200 and proof["cache"]=="no-store"
    assert proof["wlc"]=={"kind":"wlc","refs":[saved_ref]}
    assert proof["ap"]["kind"]=="ap" and len(proof["ap"]["refs"])==2
    assert saved_ref not in proof["ap"]["refs"]
    assert proof["pins"]=={"kind":"wlc-pins","bindings":[{"slot":"WLC-1","ref":saved_ref}]}
    assert proof["invalid"]==400 and proof["anonymous"] in (401,404)
    assert "192.0.2." not in str(proof) and "synthetic-key" not in str(proof)
    page.locator("#close").click()
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    page.locator('[data-settings-tab="data"]').click()
    panel=page.locator("#operator-memo-backup")
    panel.get_by_text("장비 메모 백업·복원",exact=True).click()
    panel.get_by_label("메모 종류").select_option("wlc")
    with page.expect_download() as result:
        panel.get_by_role("button",name="장비 메모 백업 다운로드").click()
    assert result.value.suggested_filename=="AWQM-wlc-notes.json"
    data=json.loads(result.value.path().read_bytes())
    assert data=={"version":1,"kind":"wlc","notes":{saved_ref:"합성 테스트 메모"}}
    uploaded=[]
    page.on("request", lambda req: uploaded.append(req.post_data or "") if req.method=="POST" else None)
    data["notes"][saved_ref]="복원할 회의실 메모"
    picker=panel.get_by_label("메모 백업 JSON 파일")
    panel.get_by_label("메모 복원 방식").select_option("replace")
    local_file={"name":"memo.json","mimeType":"application/json","buffer":json.dumps(data).encode()}
    picker.set_input_files(local_file)
    expect(panel).to_contain_text("변경 1개")
    apply=panel.get_by_role("button",name="이 브라우저에 메모 복원")
    apply.click()
    dialog=page.get_by_role("dialog",name="장비 메모 복원 확인")
    page.evaluate("""([key,ref])=>localStorage.setItem(key,JSON.stringify({[ref]:"다른 창 변경"}))""",[raw[0][0],saved_ref])
    dialog.get_by_role("button",name="복원",exact=True).click()
    expect(panel).to_contain_text("메모 또는 장비 범위가 바뀌었습니다.")
    picker.set_input_files(local_file)
    expect(apply).to_be_enabled()
    apply.click()
    dialog.get_by_role("button",name="복원",exact=True).click()
    expect(panel).to_contain_text("메모 1개를 복원했습니다.")
    assert all("복원할 회의실 메모" not in value and saved_ref not in value for value in uploaded)
    form=open_note(page)
    expect(form.get_by_role("textbox")).to_have_value("복원할 회의실 메모")
    drawer=page.locator("#detailBody")
    drawer.get_by_role("button",name="WLC-1 관심 고정",exact=True).click()
    expect(drawer.get_by_role("button",name="WLC-1 관심 고정 해제")).to_be_visible()
    page.locator("#close").click()
    def pin_panel():
        page.locator('#nav [data-view="settings"]').click()
        page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
        page.locator('[data-settings-tab="data"]').click()
        panel=page.locator("#wlc-pin-backup")
        panel.get_by_text("고정 WLC 백업·복원",exact=True).click()
        return panel
    panel=pin_panel()
    with page.expect_download() as result:
        panel.get_by_role("button",name="고정 WLC 백업 다운로드").click()
    assert result.value.suggested_filename=="AWQM-wlc-pins.json"
    pins=result.value.path().read_bytes()
    assert json.loads(pins)=={"version":1,"wlcPins":[saved_ref]} and b"WLC-1" not in pins
    form=open_note(page)
    drawer.get_by_role("button",name="WLC-1 관심 고정 해제").click()
    page.locator("#close").click()
    panel=pin_panel()
    panel.get_by_label("고정 WLC JSON 파일").set_input_files({"name":"wlc.json","mimeType":"application/json","buffer":pins})
    expect(panel).to_contain_text("추가 1개")
    panel.get_by_role("button",name="현재 화면에 WLC 복원").click()
    page.get_by_role("dialog",name="고정 WLC 복원 확인").get_by_role("button",name="복원",exact=True).click()
    expect(panel).to_contain_text("고정 WLC 1개를 추가했습니다.")
    form=open_note(page)
    expect(drawer.get_by_role("button",name="WLC-1 관심 고정 해제")).to_be_visible()
    page.locator("#close").click()
    page.reload()
    form=open_note(page)
    expect(drawer.get_by_role("button",name="WLC-1 관심 고정",exact=True)).to_be_visible()
    return raw[0][0]


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = synthetic_view(root/"records")
        with server(root/"desktop") as (url, token, devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture", "fixture-only", False, ["192.0.2.1","192.0.2.2"])
            with devices.profiles._database() as db:
                db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES(?,22,?)",
                           ("192.0.2.1", "synthetic-key"))
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page = browser.new_page(viewport={"width":390, "height":840})
                page.goto(url+"#settings="+token)
                verify(page)
                page.keyboard.press("Escape")
                expect(open_note(page,"WLC-2")).to_have_count(0)
                with devices.profiles._database() as db:
                    db.execute("UPDATE ssh_host_keys SET fingerprint=? WHERE host=?",
                               ("synthetic-key-replacement","192.0.2.1"))
                page.reload()
                expect(open_note(page).get_by_role("textbox")).to_have_value("")
            assert not devices.monitor.requests
            print("Desktop memo save/reload and changed trust identity PASS", flush=True)
        targets = [SimpleNamespace(id="WLC-1", ip="192.0.2.1"), SimpleNamespace(id="WLC-2", ip="192.0.2.2")]
        interests = UserInterests(root/"notes"/"interests.db")
        with service_fixture(root/"service",view,interests=interests,service_targets=targets,
                             wlc_note_proofs={"WLC-1":"synthetic-key"}) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page = browser.new_page(viewport={"width":1200, "height":840})
            login(page,url,"operator")
            key=verify(page)
            page.keyboard.press("Escape")
            page.get_by_role("button",name="로그아웃").click()
            login(page,url,"admin")
            form=open_note(page)
            expect(form.get_by_role("textbox")).to_have_value("")
            form.get_by_role("textbox").fill("관리자 테스트 메모")
            form.get_by_role("button", name="메모 저장").click()
            expect(form.get_by_role("status")).to_have_text("이 브라우저에 저장했어요.")
            form.get_by_role("button",name="메모 지우기").click()
            expect(form.get_by_role("status")).to_have_text("메모를 지웠어요.")
            form.get_by_role("button",name="메모 지우기 실행 취소").click()
            expect(form.get_by_role("textbox")).to_have_value("관리자 테스트 메모")
            expect(form.get_by_role("status")).to_have_text("지운 메모를 되돌렸어요.")
            assert "복원할 회의실 메모" in page.evaluate("(key)=>localStorage.getItem(key)",key)
            print("Authenticated Service account isolation and explicit clear PASS", flush=True)


if __name__=="__main__":
    main()
