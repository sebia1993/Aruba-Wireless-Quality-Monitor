"""Legacy WLC site labels use existing scope and receipt checks in unified restore."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm import dpapi
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.settings_bundle_service_browser import settings
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, \
         patch.object(dpapi,"protect",side_effect=lambda value:b"x"+value), \
         patch.object(dpapi,"unprotect",side_effect=lambda value:value[1:]):
        with server(Path(tmp)/"desktop") as (url,token,devices),pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")
        ) as browser:
            devices.dispatch(dict(action="configure",username="fixture",password="fixture-only",
                                  remember=False,hosts=["192.0.2.1","192.0.2.2"]))
            store=devices.profiles
            a,b=store.list()
            fp="SHA256:"+"A"*43
            with store._database() as db:
                db.executemany("INSERT INTO ssh_host_keys VALUES (?,22,?)",[(item.host,fp) for item in (a,b)])
            context=tuple(((item.host,fp),"fixture-"+item.id) for item in (a,b))
            store.set_wlc_sites({a.id:"시험 동관"},store.wlc_sites()["revision"])
            group={"id":"synthetic-group","type":"ha","name":"시험 이중화",
                   "members":[{"controller":a.id,"role":"Active"},{"controller":b.id,"role":"Standby"}]}
            store.set_display_groups([group],store.display_groups()["revision"])
            store.set_wan_slow_link(a,True)
            with patch.object(devices.monitor,"_wlc_backup_context",return_value=context,create=True) as verified:
                page=browser.new_page()
                page.goto(url+"#settings="+token)
                page.locator('#nav [data-view="settings"]').click()
                page.get_by_role("navigation", name="설정 바로가기").get_by_role("button", name="장비 관리", exact=True).click()
                page.locator('[data-settings-tab="data"]').click()
                panel=page.locator("#operator-unified-settings-bundle")
                with page.expect_download() as download:
                    panel.get_by_role("button",name="통합 백업 다운로드").click()
                raw=download.value.path().read_bytes()
                metadata=json.loads(raw)["sections"]["wlcMetadata"]["payload"]
                assert set(metadata)=={"sites","groups","links"}
                assert list(metadata["sites"]["siteNames"].values())==["시험 동관"]
                assert fp.encode() not in raw and a.host.encode() not in raw and b"fixture-only" not in raw
                assert len(metadata["groups"]["displayGroups"])==1
                store.set_display_groups([],store.display_groups()["revision"])
                store.set_wlc_sites({},store.wlc_sites()["revision"])
                store.set_wan_slow_link(a,False)
                picker=panel.get_by_label("통합 설정 파일")
                status=panel.get_by_role("status")
                malformed=dict(metadata["sites"], wlc=metadata["links"]["wlc"])
                picker.set_input_files({"name":"legacy-mixed.json","mimeType":"application/json",
                                        "buffer":json.dumps(malformed).encode()})
                expect(status).to_contain_text("지원되는 통합 설정 파일이 아닙니다")
                picker.set_input_files({"name":"legacy-sites.json","mimeType":"application/json",
                                        "buffer":json.dumps(metadata["sites"]).encode()})
                expect(status).to_contain_text("구버전 WLC 메타데이터")
                select=panel.get_by_label("복원할 WLC 메타데이터")
                expect(select).to_have_value("")
                assert select.locator("option").count()==2
                select.select_option("sites")
                preview=panel.get_by_role("button",name="선택한 설정 미리보기")
                apply=panel.get_by_role("button",name="미리 본 설정 복원")
                status=panel.get_by_role("status")
                preview.click()
                expect(status).to_contain_text("지점·건물 표시명 변경 1건")
                assert store.wlc_sites()["group_names"]=={}
                verified.return_value=()
                apply.click()
                expect(status).to_contain_text("WLC 메타데이터: 미적용")
                assert store.wlc_sites()["group_names"]=={}
                verified.return_value=context
                preview.click()
                apply.click()
                expect(status).to_contain_text("지점·건물 표시명 1개 적용")
                assert store.wlc_sites()["group_names"]=={a.id:"시험 동관"}
                assert not store.wan_slow_link(a)
                assert store.display_groups()["groups"]==[]
                for kind,check in (
                    ("groups",lambda:len(store.display_groups()["groups"])==1 and
                                      store.display_groups()["groups"][0]["name"]=="시험 이중화"),
                    ("links",lambda:store.wan_slow_link(a)),
                ):
                    picker.set_input_files({"name":"legacy-"+kind+".json","mimeType":"application/json",
                                            "buffer":json.dumps(metadata[kind]).encode()})
                    expect(status).to_contain_text("구버전 WLC 메타데이터")
                    expect(select).to_have_value("")
                    expect(apply).to_be_disabled()
                    select.select_option(kind)
                    preview.click()
                    if kind=="links":
                        expect(status).to_contain_text("저속망 설정 변경 0건")
                        expect(apply).to_be_disabled()
                        assert not check()
                        panel.get_by_label("복원 방식 ").select_option("replace")
                        preview.click()
                        expect(status).to_contain_text("저속망 설정 변경 1건")
                    expect(apply).to_be_enabled()
                    assert not check()
                    apply.click()
                    expect(status).to_contain_text("1개 적용")
                    assert check()
                    assert store.wlc_sites()["group_names"]=={a.id:"시험 동관"}
                assert not devices.monitor.requests
        root=Path(tmp)
        view=synthetic_view(root/"service-observations")
        with service_fixture(root/"service",view) as (service_url,cert),pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as service_browser:
            page=service_browser.new_page()
            login(page,service_url,"operator")
            panel=settings(page)
            writes=[]
            page.on("request",lambda r:writes.append(r.url) if r.method!="GET" else None)
            panel.get_by_label("통합 설정 파일").set_input_files(
                {"name":"legacy-sites.json","mimeType":"application/json",
                 "buffer":json.dumps(metadata["sites"]).encode()})
            expect(panel.get_by_role("status")).to_contain_text("확인된 Desktop 장비에서만")
            expect(panel.get_by_role("button",name="미리 본 설정 복원")).to_be_disabled()
            assert writes==[]
    print("Legacy WLC metadata: separate sites, groups and links; preview read-only, stale scope rejected, no device requests")


if __name__=="__main__":
    main()
