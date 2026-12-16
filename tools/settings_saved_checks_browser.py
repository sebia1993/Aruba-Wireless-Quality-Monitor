"""Actual Desktop ordinary Settings actions with synthetic saved-device probes only."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server


def main():
    chrome=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as folder, sync_playwright() as pw, server(Path(folder)) as (url,key,devices), pw.chromium.launch(executable_path=chrome) as browser:
        profiles=devices.profiles
        hosts=[f"192.0.2.{i}" for i in range(1,8)]
        profiles.configure_shared("fixture","fixture-only-password",False,hosts)
        running,paused,*eligible=profiles.list()
        devices.monitor.states[running.id]={"profile":running,"running":True}
        profiles.set_collection_paused(paused,True)
        page=browser.new_page()
        page.set_default_timeout(7000)
        page.goto(url+"#settings="+key)
        page.locator('#nav [data-view="settings"]').click()
        page.locator('[data-settings-tab="devices"]').click()
        login=page.get_by_role("button",name="전체 로그인 확인",exact=True)
        preflight=page.locator("#preflight")
        note=page.locator("#saved-check-scope")
        expect(login).to_be_enabled()
        observed=[]
        def record(request):
            if request.url.endswith("/api/desktop/devices") and request.method=="POST":
                observed.append(json.loads(request.post_data or "{}"))
        page.on("request",record)
        addresses=page.locator("#hosts")
        addresses.fill("\n".join(hosts+["192.0.2.18"]))
        expect(login).to_be_disabled()
        expect(preflight).to_be_disabled()
        expect(note).to_contain_text("먼저 저장")
        assert not [r for r in observed if r.get("action") in ("configure","configure_start","test_all","preflight_all")]
        addresses.fill("\n".join(hosts))
        if login.is_disabled():
            page.reload()
            page.locator('#nav [data-view="settings"]').click()
            page.locator('[data-settings-tab="devices"]').click()
        for button,action in ((login,"test_all"),(preflight,"preflight_all")):
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and
                   r.request.method=="POST" and json.loads(r.request.post_data).get("action")==action) as reply:
                button.click()
            assert reply.value.json()["check_scope"]=={"scheduled":5,"running":1,"paused":1}
            expect(note).to_contain_text("수집 중 1대 · 일시정지 1대")
            expect(button).to_be_enabled()
            page.wait_for_function("""()=>[...document.querySelectorAll('#test-results tr')].filter(x=>
              ['success','failed'].includes(x.dataset.testStatus)).length>=5""")
            if action=="test_all":
                assert not devices.monitor.states[eligible[0].id].get("preflight")
            else:
                assert devices.monitor.states[eligible[0].id]["preflight"]["active"]=="permission_denied"
        assert [r for r in observed if r.get("action") in ("test_all","preflight_all")]==[
            {"action":"test_all"},{"action":"preflight_all"}]
        assert all(probe and identifier not in (running.id,paused.id) for identifier,probe in devices.monitor.requests)
        assert not [r for r in observed if r.get("action") in ("configure","configure_start","start_all")]
        assert [item.host for item in profiles.list()]==hosts
    print("Saved-config login and preflight are separate read-only actions; draft, running and paused scopes excluded")


if __name__=="__main__":
    main()
