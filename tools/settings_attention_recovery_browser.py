"""S09: a recovered selected row moves without retargeting a live draft."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.settings_site_row_browser import enter


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw, pw.chromium.launch(
            executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        with server(Path(tmp)) as (url,key,devices):
            profiles=devices.profiles
            devices.dispatch({"action":"configure","username":"fixture","password":"synthetic",
                              "remember":False,"hosts":["192.0.2.1"]})
            devices.dispatch({"action":"stage_device_batch","raw":"192.0.2.2\n192.0.2.3",
                              "revision":devices.observation_scope_revision})
            first,target,other=profiles.list()
            guards={p.id:profiles.device_batch_credential(p)[0] for p in (target,other)}
            for p in (target,other):
                assert profiles.record_device_batch_review(p,guards[p.id],"auth_failed")
            page=browser.new_page()
            enter(page,url,key)
            page.get_by_label("표 정렬 (표시만 변경)").select_option("name-asc")
            rows=page.locator("#test-results tr[data-id]")
            expect(rows.first).to_have_attribute("data-id",target.id)
            row=rows.filter(has=page.get_by_role("button",name="지점·건물 표시명 편집",exact=False))
            assert row.count()==3
            page.locator(f'#test-results tr[data-id="{target.id}"]').get_by_role(
                "button",name="지점·건물 표시명 편집",exact=False).click()
            editor=page.locator("#wlc-site-controller")
            draft=page.locator("#wlc-site-name")
            expect(editor).to_have_value(target.id)
            draft.fill("synthetic pending")
            # Simulate the saved result of recovery; no equipment is contacted.
            pin="SHA256:"+"A"*43
            with profiles._database() as db:
                db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)",(target.host,pin))
            assert profiles.record_device_batch_review(target,guards[target.id],"verified_wlc",unknown_key=pin)
            page.evaluate("window.awqmRefreshDevices()")
            expect(rows.first).to_have_attribute("data-id",other.id)
            expect(page.locator(f'#test-results tr[data-id="{target.id}"]')).to_have_attribute(
                "data-registration-review","verified")
            expect(editor).to_have_value(target.id)
            expect(draft).to_have_value("synthetic pending")
            with page.expect_request(lambda req: req.url.endswith("/api/desktop/devices") and
                                     "set_wlc_site_row" in (req.post_data or "")) as saved:
                page.locator("#wlc-site-save").click()
            payload=json.loads(saved.value.post_data)
            assert (payload["id"],payload["host"])==(target.id,target.host)
            expect(page.locator("#wlc-site-status")).to_contain_text("표시명을 저장했습니다")
            assert profiles.wlc_sites()["group_names"]=={target.id:"synthetic pending"}
            assert not devices.monitor.requests
            page.close()
    print("S09 Desktop: attention recovery reordered rows, preserved selected draft and exact save target; zero device requests")


if __name__=="__main__":
    main()
