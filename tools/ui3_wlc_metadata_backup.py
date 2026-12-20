"""Chromium coverage of Desktop WLC metadata; synthetic profiles only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm import dpapi
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def settings(page):
    page.locator('#nav [data-view="settings"]').click()
    page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
    page.locator('[data-settings-tab="data"]').click()
    return page.locator("#wlc-metadata-backup")


def desktop(page, devices, base, token):
    devices.dispatch(dict(action="configure", username="fixture", password="fixture-only",
                          remember=False, hosts=["192.0.2.1","192.0.2.2"]))
    store = devices.profiles
    a,b = store.list()
    fp = "SHA256:" + "A"*43
    with store._database() as db:
        db.executemany("INSERT INTO ssh_host_keys VALUES (?,22,?)", [(item.host,fp) for item in (a,b)])
    contexts = tuple(((item.host,fp),"fixture-"+item.id) for item in (a,b))
    group = {"id":"synthetic-group","type":"ha","name":"시험 이중화",
             "members":[{"controller":a.id,"role":"Active"},{"controller":b.id,"role":"Standby"}]}
    store.set_wlc_sites({a.id:"시험 동관"},store.wlc_sites()["revision"])
    store.set_display_groups([group],store.display_groups()["revision"])
    store.set_wan_slow_link(a, True)

    with patch.object(devices.monitor,"_wlc_backup_context",return_value=contexts,create=True):
        page.goto(base+"#settings="+token)
        panel = settings(page)
        expect(panel).to_be_visible()
        panel.locator("summary").click()
        kind=panel.get_by_label("WLC 백업 종류")
        mode=panel.get_by_label("WLC 복원 방식")
        upload=panel.get_by_label("WLC 백업 JSON 파일")
        preview=panel.get_by_role("button",name="변경 미리보기")
        apply=panel.get_by_role("button",name="미리본 변경 복원")
        notice=panel.get_by_role("status")
        calls = []
        def watch(req):
            if req.url.endswith("/api/desktop/wlc-metadata-backup"):
                calls.append(req.method)
        page.on("request",watch)
        for invalid in (b'{"version":1,"siteNames":{},"password":"SYNTHETIC-NOT-FOR-REQUEST"}',
                        b'{"version":1,"siteNames":{},"siteNames":{}}'):
            upload.set_input_files({"name":"invalid.json","mimeType":"application/json","buffer":invalid})
            preview.click()
            expect(notice).to_contain_text("지원하지 않는 백업 형식")
            expect(apply).to_be_disabled()
            assert not calls
        for selected,key,label,switch,unchanged,restored in (
            ("sites","siteNames","시험 동관",
             lambda:store.set_wlc_sites({},store.wlc_sites()["revision"]),
             lambda:store.wlc_sites()["group_names"]=={},
             lambda:store.wlc_sites()["group_names"]=={a.id:"시험 동관"}),
            ("groups","displayGroups","시험 이중화",
             lambda:store.set_display_groups([],store.display_groups()["revision"]),
             lambda:store.display_groups()["groups"]==[],
             lambda:len(store.display_groups()["groups"])==1 and store.display_groups()["groups"][0]["name"]==group["name"]),
            ("links","wlc","저속망 꺼짐 → 켜짐",
             lambda:store.set_wan_slow_link(a,False),lambda:not store.wan_slow_link(a),lambda:store.wan_slow_link(a)),
        ):
            kind.select_option(selected)
            mode.select_option("replace")
            with page.expect_download() as download:
                panel.get_by_role("button",name="WLC 백업 다운로드").click()
            item=download.value; raw=item.path().read_bytes()
            assert key in json.loads(raw)
            assert fp.encode() not in raw and a.host.encode() not in raw and b"fixture-only" not in raw
            switch()
            upload.set_input_files({"name":item.suggested_filename,"mimeType":"application/json","buffer":raw})
            expect(apply).to_be_disabled()
            preview.click()
            expect(panel).to_contain_text(label)
            assert unchanged()
            if selected=="links":
                mode.select_option("merge")
                expect(apply).to_be_disabled()
                mode.select_option("replace")
                preview.click()
                expect(panel).to_contain_text(label)
            apply.click()
            dialog=page.get_by_role("dialog",name="WLC 메타 설정 복원 확인")
            dialog.get_by_role("button",name="취소").click()
            assert unchanged()
            apply.click()
            dialog.get_by_role("button",name="복원",exact=True).click()
            expect(notice).to_contain_text("1개를 복원했습니다")
            assert restored()
        assert not devices.monitor.requests


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, \
         patch.object(dpapi,"protect",side_effect=lambda value:b"x"+value), \
         patch.object(dpapi,"unprotect",side_effect=lambda value:value[1:]):
        root=Path(tmp)
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as browser:
            page=browser.new_page(viewport={"width":390,"height":840})
            desktop(page,devices,base,token)
        with service_fixture(root/"service",synthetic_view(root/"records")) as (base,cert), pw.chromium.launch(
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            for role in ("admin","operator"):
                page=browser.new_page()
                login(page,base,role)
                expect(settings(page)).to_have_count(0)
    print("Desktop WLC metadata browser round-trip for sites/groups/links, authenticated HTTPS read-only PASS")


if __name__ == "__main__":
    main()
