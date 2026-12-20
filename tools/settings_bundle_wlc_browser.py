"""Real unified Desktop WLC metadata restore with isolated verified-host fixtures."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm import dpapi
from tools.browser_device_validation import server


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
                store.set_wlc_sites({},store.wlc_sites()["revision"])
                store.set_wan_slow_link(a,False)
                panel.locator("input[type=file]").set_input_files({"name":"wlc.json","mimeType":"application/json","buffer":raw})
                panel.get_by_role("checkbox",name="화면 설정",exact=False).uncheck()
                policy=panel.get_by_role("checkbox",name="장비·운영 정책",exact=False)
                if policy.is_enabled():
                    policy.uncheck()
                select=panel.get_by_label("복원할 WLC 메타데이터")
                expect(select).to_have_value("")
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
                assert not devices.monitor.requests
    print("Unified WLC Desktop: genuine export and receipt, stale WLC rejected, selected sites restored, unchecked slow-link unchanged, no device requests")


if __name__=="__main__":
    main()
