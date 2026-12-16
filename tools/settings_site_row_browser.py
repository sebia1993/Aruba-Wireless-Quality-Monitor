"""Prove bounded ordinary Desktop row metadata editing and unchanged Service scope."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def enter(page,url,key):
    page.set_default_timeout(7000)
    page.goto(url+"#settings="+key)
    page.locator('#nav [data-view="settings"]').click()
    page.locator('[data-settings-tab="devices"]').click()


def main():
    chrome=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        root=Path(folder)
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=chrome) as browser:
            profiles=devices.profiles
            hosts=[f"192.0.2.{n}" for n in range(1,8)]
            profiles.configure_shared("fixture","not-used",False,hosts)
            a,b,*rest=profiles.list()
            original={item.id:f"구역 {i}" for i,item in enumerate([a,b,*rest])}
            profiles.set_wlc_sites(original,profiles.wlc_sites()["revision"])
            normal,stale=browser.new_page(),browser.new_page()
            for page in (normal,stale):
                enter(page,url,key)
                row=page.locator(f'#test-results tr[data-id="{b.id}"]')
                row.get_by_role("button",name="지점·건물 표시명 편집",exact=False).click()
                expect(page.locator("#wlc-site-name")).to_have_value(original[b.id])
                expect(page.locator("#wlc-site-name")).to_be_focused()
                expect(page.locator("#wlc-site-controller")).to_have_value(b.id)
            normal.locator("#wlc-site-name").fill("별관 2층")
            with normal.expect_request(lambda r:r.url.endswith("/api/desktop/devices") and
                   r.method=="POST" and "set_wlc_site_row" in (r.post_data or "")) as action:
                normal.locator("#wlc-site-save").click()
            payload=json.loads(action.value.post_data)
            assert payload["id"]==b.id and payload["host"]==b.host and "group_names" not in payload
            expect(normal.locator("#wlc-site-status")).to_contain_text("표시명을 저장했습니다")
            assert profiles.wlc_sites()["group_names"]=={**original,b.id:"별관 2층"}
            assert [item.host for item in profiles.list()]==hosts
            stale.locator("#wlc-site-name").fill("오래된 입력")
            stale.locator("#wlc-site-save").click()
            expect(stale.locator("#wlc-site-status")).to_contain_text("새로 불러오세요")
            assert profiles.wlc_sites()["group_names"]=={**original,b.id:"별관 2층"}
            current=profiles.wlc_sites()["revision"]
            mismatch={**payload,"revision":current,"host":a.host,"group_name":""}
            conn=normal.request.post(url.rstrip("/")+"/api/desktop/devices",data=json.dumps(mismatch),
                headers={"Origin":url.rstrip("/"),"X-AWQM-Settings":key,"Content-Type":"application/json"})
            assert conn.status==400 and profiles.wlc_sites()["group_names"][b.id]=="별관 2층"
            normal.locator("#wlc-site-clear").click()
            expect(normal.locator("#wlc-site-status")).to_contain_text("표시명을 해제했습니다")
            other_names={k:v for k,v in original.items() if k!=b.id}
            assert profiles.wlc_sites()["group_names"]==other_names
            # Reuse the slot with a different host. Even a caller attaching the
            # new revision to an old slot/host pair cannot write the row.
            changed=hosts.copy()
            changed[1]="192.0.2.18"
            profiles.configure_shared("fixture","not-used",False,changed)
            current=profiles.wlc_sites()["revision"]
            assert next(item for item in profiles.list() if item.id==b.id).host=="192.0.2.18"
            stale_host={**payload,"revision":current,"group_name":"과거 장비 이름"}
            response=normal.request.post(url.rstrip("/")+"/api/desktop/devices",data=json.dumps(stale_host),
                headers={"Origin":url.rstrip("/"),"X-AWQM-Settings":key,"Content-Type":"application/json"})
            assert response.status==400 and profiles.wlc_sites()["group_names"]==other_names
            assert not devices.monitor.requests
        view=synthetic_view(root/"observations")
        try:
            with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(
                    executable_path=chrome,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                page.set_default_timeout(7000)
                login(page,url,"admin")
                page.locator('#nav [data-view="settings"]').click()
                expect(page.locator('#settings-tabs')).to_be_visible()
                expect(page.get_by_role("button",name="지점·건물 표시명 편집",exact=False)).to_have_count(0)
                result=page.evaluate("""async body=>{
                  const r=await fetch('/api/desktop/devices',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
                  return r.status;
                }""",payload)
                assert result in (403,404),result
        finally:
            view.store.close()
    print("Desktop site edit uses one ID/host/revision row, stale host/tab denied, authorized HTTPS remains read-only for Desktop metadata")


if __name__=="__main__":
    main()
