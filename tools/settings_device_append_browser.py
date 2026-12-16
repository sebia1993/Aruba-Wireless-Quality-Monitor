"""Exact existing-profile append with authenticated Desktop and synthetic SQLite fixtures."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.settings_site_row_browser import enter


def main():
    with TemporaryDirectory() as folder, sync_playwright() as pw:
        root=Path(folder)
        with server(root/"desktop") as (url,key,devices), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            profiles=devices.profiles
            hosts=[f"192.0.2.{i}" for i in range(1,7)]
            profiles.configure_shared("fixture","not-used",False,hosts)
            original=profiles.list()
            slots=[p.id for p in original]
            labels={p.id:f"기존 표시 {n}" for n,p in enumerate(original)}
            profiles.set_wlc_sites(labels,profiles.wlc_sites()["revision"])
            groups=[{"id":name,"type":"cluster","name":name,
                     "members":[{"controller":slot,"role":""} for slot in members]}
                    for name,members in (("east",slots[:4]),("west",slots[4:]))]
            profiles.set_display_groups(groups,profiles.display_groups()["revision"])
            first=original[0]
            candidate,revision=profiles.exception_candidate(first,"fixture-exception","not-used-either")
            profiles.save_verified_exception(first,candidate,"not-used-either",False,revision)

            def retained_rows():
                with profiles._database() as db:
                    snapshots={name:db.execute(f"SELECT * FROM {name} ORDER BY 1").fetchall()
                               for name in ("shared_account","default_account","wlc_account_exceptions")}
                    snapshots["existing_profiles"]=db.execute(
                        "SELECT * FROM profiles WHERE id IN (?,?,?,?,?,?) ORDER BY id",slots).fetchall()
                return snapshots

            retained=retained_rows()
            old_collector={"running":True,"profile":first,"observed_at":1700000000,
                           "connection":"SSH 인증 성공","status":"조회 완료","observation":"정상 관측"}
            devices.monitor.states[first.id]=dict(old_collector)
            old_shared=profiles.shared_credentials()
            page=browser.new_page()
            enter(page,url,key)
            rows=page.locator("#test-results tr[data-id]")
            expect(rows).to_have_count(6)
            field=page.get_by_label("추가할 관리 IP")
            add=page.get_by_role("button",name="장비 추가",exact=True)
            result=page.locator("#append-device-result")
            field.fill("192.0.2.7\ninvalid fixture\n192.0.2.2")
            add.click()
            expect(result).to_contain_text("2번: 올바른 관리 IP가 아닙니다.")
            expect(result).to_contain_text("3번: 이미 등록됐거나 입력이 중복됐습니다.")
            assert profiles.list()==original and retained_rows()==retained
            field.fill("192.0.2.7")
            with page.expect_request(lambda r:r.url.endswith("/api/desktop/devices")
                                     and "append_devices" in (r.post_data or "")) as request:
                add.click()
            payload=json.loads(request.value.post_data)
            assert set(payload)=={"action","hosts","revision"}
            expect(result).to_contain_text("1대 추가 확인")
            expect(rows).to_have_count(7)
            assert profiles.list()[:6]==original
            assert retained_rows()==retained
            assert devices.monitor.state(first.id)==old_collector
            assert profiles.shared_credentials()==old_shared
            assert profiles.wlc_sites()["group_names"]==labels
            assert profiles.display_groups()["groups"]==groups
            assert not devices.monitor.requests
            added=profiles.list()[-1]
            assert added.host=="192.0.2.7" and added.id not in slots

            response=page.request.post(url.rstrip("/")+"/api/desktop/devices",
                 data=json.dumps({**payload,"hosts":["192.0.2.8"]}),
                 headers={"Origin":url.rstrip("/"),"X-AWQM-Settings":key,"Content-Type":"application/json"})
            assert response.status==400
            assert len(profiles.list())==7
            assert retained_rows()==retained

            # Scope-aware pre-existing MM control still affects this exact new
            # identity, and dismissing its confirmation makes no mutation.
            page.locator("#slot").select_option(added.id)
            role=page.locator("#device-role")
            expect(role).to_have_value("wlc")
            page.once("dialog",lambda dialog: dialog.dismiss())
            role.select_option("mm")
            expect(role).to_have_value("wlc")
            assert profiles.device_role(added)=="wlc"
            page.once("dialog",lambda dialog: dialog.accept())
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices")
                                      and "device_role" in (r.request.post_data or "")) as role_reply:
                role.select_option("mm")
            assert role_reply.value.status==200
            assert role_reply.value.json()["id"]==added.id
            expect(role).to_have_value("mm")
            assert profiles.device_role(added)=="mm"
            assert all(profiles.device_role(p)=="wlc" for p in original)
            assert retained_rows()==retained
            assert devices.monitor.state(first.id)==old_collector
            assert profiles.wlc_sites()["group_names"]==labels
            assert profiles.display_groups()["groups"]==groups
            assert not devices.monitor.requests
    print("Desktop six-to-seven additive save; per-line validation; stale scope rejected; MM cancel/commit; original rows, groups, account and exception unchanged")


if __name__=="__main__":
    main()
