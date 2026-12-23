"""Desktop scoped search and private, explicit Service AP alias editing."""
from tools.ui3_routes import open_ap_equipment
from tools.ui3_routes import open_ap_mode, open_all_ap
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def open_ap(page):
    page.set_default_timeout(6500)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    # Alias and summary journeys require the full physical inventory, not
    # the intentionally narrower default AP confirmation-needed cohort.
    open_all_ap(page)
    return page.locator('table[data-column-schema="obs-ap"] tbody tr')



def check_alias_backup(page,alias,new_label):
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    page.locator('[data-settings-tab="data"]').click()
    backup=page.locator("#ap-alias-backup")
    backup.get_by_text("내 AP 위치 별칭 백업·복원",exact=True).click()
    with page.expect_download(timeout=5000) as result:
        backup.get_by_role("button",name="내 위치 별칭 백업 다운로드").click()
    downloaded=result.value
    assert downloaded.suggested_filename=="AWQM-ap-location-aliases.json"
    data=json.loads(downloaded.path().read_bytes())
    ref,=data["aliases"]
    assert data["aliases"][ref]==alias
    uploads=[]
    page.on("request",lambda r: uploads.append(r.post_data) if r.method=="POST" and
            ("/api/settings/ap-alias-backup" in r.url or "/api/settings/ap-alias-backup" in (r.post_data or ""))
            and "selection" in (r.post_data or "") else None)
    picker=backup.get_by_label("위치 별칭 JSON 파일")
    picker.set_input_files({"name":"private.json","mimeType":"application/json",
                            "buffer":b'{"version":1,"aliases":{},"password":"DO-NOT-SEND"}'})
    expect(backup).to_contain_text("지원되는 위치 별칭 백업 파일이 아닙니다.")
    assert uploads==[]

    data["aliases"][ref]=new_label
    picker.set_input_files({"name":"aliases.json","mimeType":"application/json", "buffer":json.dumps(data).encode()})
    backup.get_by_label("별칭 복원 방식").select_option("replace")
    backup.get_by_role("checkbox",name=new_label).check()
    assert uploads==[]
    backup.get_by_role("button",name="선택한 별칭 미리보기").click()
    expect(backup).to_contain_text("변경 1개")
    apply=backup.get_by_role("button",name="선택한 별칭 복원")
    apply.click()
    confirm=page.get_by_role("dialog",name="내 위치 별칭 복원 확인")
    confirm.get_by_role("button",name="복원",exact=True).click()
    expect(backup).to_contain_text("별칭 1개를 복원했습니다.")
    assert len(uploads)==2 and all("DO-NOT-SEND" not in item for item in uploads)

def check_pins_backup(page, interests, user, view):
    anchor=next(row["id"] for row in view.rows if view.physical_interest_target(row["id"]))
    group=view.ap_radios(anchor,ap_fingerprint=interests.ap_fingerprint)["group_id"]
    interests.add_ap(user,group,anchor,view)
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    page.locator('[data-settings-tab="data"]').click()
    panel=page.locator("#ap-pin-backup")
    panel.get_by_text("고정 AP 백업·복원",exact=True).click()
    with page.expect_download(timeout=5000) as result:
        panel.get_by_role("button",name="고정 AP 백업 다운로드").click()
    result=result.value
    assert result.suggested_filename=="AWQM-ap-pins.json"
    raw=result.path().read_bytes()
    assert len(json.loads(raw)["apPins"])==1 and group.encode() not in raw
    interests.remove(user,group,view)
    writes=[]
    page.on("request",lambda req:writes.append(req.post_data or "") if req.method=="POST"
            and "selection" in (req.post_data or "") else None)
    picker=panel.get_by_label("고정 AP JSON 파일")
    picker.set_input_files({"name":"bad.json","mimeType":"application/json",
                            "buffer":b'{"version":1,"apPins":[],"password":"MARKER"}'})
    expect(panel).to_contain_text("지원되는 고정 AP 백업 파일이 아닙니다.")
    assert writes==[]
    picker.set_input_files({"name":"pins.json","mimeType":"application/json","buffer":raw})
    expect(panel).to_contain_text("추가 1개")
    assert interests.list(user,view)["total"]==0
    panel.get_by_role("button",name="고정 AP 추가 복원").click()
    page.get_by_role("dialog",name="고정 AP 복원 확인").get_by_role("button",name="복원",exact=True).click()
    expect(panel).to_contain_text("고정 AP 1개를 추가했습니다.")
    assert interests.list(user,view)["total"]==1
    assert len(writes)==2 and all("MARKER" not in item for item in writes)


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        alias="서관회의실"
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as br:
            d=devices.operations
            key=d.interests.ap_fingerprint("fixture:02:00:00:00:00:02")
            d.focus.set_location(key,alias)
            with patch.object(d.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":850})
                page.goto(base+"#settings="+token)
                rows=open_ap(page)
                expect(rows).to_have_count(2)
                expect(rows.filter(has_text="TEST-SECOND-AP").locator(".ap-location-alias")).to_have_text("위치 별칭: "+alias)
                q=page.locator("#obs-hub-query")
                q.fill(alias)
                expect(rows).to_have_count(1)
                expect(rows.first.get_by_role("button",name="TEST-SECOND-AP",exact=True)).to_be_visible()
                expect(rows.first.locator(".ap-location-alias")).to_have_text("위치 별칭: "+alias)
                if not page.locator("#obs-hub-wlc").is_visible():
                    page.locator("#obs-radio-filter-details > summary").click()
                page.locator("#obs-hub-wlc").select_option("WLC-1")
                expect(rows.first.get_by_role("button",name="TEST-SECOND-AP",exact=True)).to_have_count(0)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
                req=page.request.post(base.rstrip("/")+"/api/desktop/analysis",data={"source":"/api/settings/ap-alias-backup"})
                assert req.status==403
                check_alias_backup(page,alias,"데스크톱 새 별칭")
                assert d.focus.locations()[key]=="데스크톱 새 별칭"
                check_pins_backup(page,d.interests,"desktop-user",view)
            assert not devices.monitor.requests
            print("Desktop scoped AP alias search PASS",br.version,flush=True)
        service_interests=UserInterests(root/"aliases.db")
        with service_fixture(root/"service",view,interests=service_interests) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as br:
            page=br.new_page(viewport={"width":1200,"height":850})
            login(page,url,"operator")
            rows=open_ap(page)
            expect(rows).to_have_count(2)
            expect(rows.locator(".ap-location-alias")).to_have_count(0)
            page.locator("#obs-hub-query").fill(alias)
            expect(rows.get_by_role("button",name="TEST-SECOND-AP",exact=True)).to_have_count(0)
            page.locator("#obs-hub-query").fill("")
            rows.get_by_role("button",name="TEST-SECOND-AP",exact=True).click()
            detail=page.locator("#detailBody")
            alias_requests=[]
            page.on("request", lambda r: alias_requests.append(r.method) if "/api/observations/ap-alias" in r.url else None)
            open_ap_equipment(page)
            expect(detail.get_by_role("button",name="내 위치 별칭 편집")).to_be_visible()
            assert alias_requests==[]
            detail.get_by_role("button",name="내 위치 별칭 편집").click()
            field=detail.get_by_label("내 위치 별칭",exact=True)
            expect(field).to_be_enabled()
            expect(field).to_have_value("")
            field.fill(alias)
            detail.get_by_role("button",name="내 위치 별칭 저장").click()
            expect(detail).to_contain_text("내 위치 별칭을 저장했습니다.")
            assert alias_requests==["GET","POST"]
            detail.get_by_role("button",name="내 위치 별칭 다시 읽기").click()
            expect(field).to_have_value(alias)
            expect(field).to_be_enabled()
            page.locator("#close").click()
            q=page.locator("#obs-hub-query")
            q.fill(alias)
            own_row=rows.get_by_role("button",name="TEST-SECOND-AP",exact=True)
            expect(own_row).to_be_visible()
            expect(rows.locator(".ap-location-alias")).to_have_text("내 위치 별칭: "+alias)
            q.fill("")
            expect(rows).to_have_count(2)
            expect(rows.locator(".ap-location-alias")).to_have_count(0)
            page.locator('#nav [data-view=observations]').focus()
            page.keyboard.press("Control+k")
            expect(page.get_by_role("dialog",name="빠른 이동")).to_have_count(0)
            page.keyboard.press("/")
            expect(q).to_be_focused()
            q.fill(alias)
            own_row.press("Enter")
            open_ap_equipment(page)
            detail.get_by_role("button",name="내 위치 별칭 편집").click()
            expect(field).to_have_value(alias)
            other=br.new_page()
            login(other,url,"admin")
            other_rows=open_ap(other)
            other.locator("#obs-hub-query").fill(alias)
            expect(other_rows.get_by_role("button",name="TEST-SECOND-AP",exact=True)).to_have_count(0)
            other.locator("#obs-hub-query").fill("")
            other_rows.get_by_role("button",name="TEST-SECOND-AP",exact=True).click()
            other_detail=other.locator("#detailBody")
            open_ap_equipment(other)
            other_detail.get_by_role("button",name="내 위치 별칭 편집").click()
            expect(other_detail.get_by_label("내 위치 별칭",exact=True)).to_be_enabled()
            expect(other_detail.get_by_label("내 위치 별칭",exact=True)).to_have_value("")
            page.locator("#close").click()
            new_label="본관 회의실"
            check_alias_backup(page,alias,new_label)
            rows=open_ap(page)
            expect(page.locator("#obs-hub-query")).to_have_value(alias)
            page.locator("#obs-hub-query").fill(new_label)
            rows.get_by_role("button",name="TEST-SECOND-AP",exact=True).click()
            open_ap_equipment(page)
            detail.get_by_role("button",name="내 위치 별칭 편집").click()
            expect(field).to_have_value(new_label)
            field.fill("")
            detail.get_by_role("button",name="내 위치 별칭 저장").click()
            expect(detail).to_contain_text("내 위치 별칭을 지웠습니다.")
            page.locator("#close").click()
            check_pins_backup(page,service_interests,"fixture-operator",view)
            print("Authenticated Service AP alias and pin backup PASS",br.version,flush=True)


if __name__=="__main__":
    main()
