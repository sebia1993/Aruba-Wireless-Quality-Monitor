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
            page.locator("#show-append").click()
            for selector in ("#account-inputs", "#host-inputs", "#manual-device-actions"):
                expect(page.locator(selector)).to_be_hidden()
            field=page.get_by_label("추가할 관리 IP")
            result=page.locator("#append-device-result")
            field.fill("192.0.2.7\ninvalid fixture\n192.0.2.2")
            page.locator("#preview-device-batch").click()
            expect(result).to_contain_text("신규 1대 · 이미 등록 1건")
            expect(result).to_contain_text("형식 오류 2건")
            assert profiles.list()==original and retained_rows()==retained
            # This retained compatibility API is independent of reviewed
            # registration in the Desktop UI, exercised by the new scenario.
            payload={"action":"append_devices","hosts":["192.0.2.7"],
                     "revision":devices.observation_scope_revision}
            appended=page.request.post(url.rstrip("/")+"/api/desktop/devices",data=json.dumps(payload),
                 headers={"Origin":url.rstrip("/"),"X-AWQM-Settings":key,"Content-Type":"application/json"})
            assert appended.status==200 and appended.json()["added"]==1
            page.reload()
            enter(page,url,key)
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
            # In the same seven-row session, replace one of the original four
            # east-cluster members in the draft, then cancel the impact dialog.
            after_add=profiles.list()
            post=[]
            page.on("request",lambda req: post.append(req.post_data_json.get("action"))
                    if req.url.endswith("/api/desktop/devices") and req.method=="POST" else None)
            page.locator("#hosts").fill("\n".join([*hosts[:3],"192.0.2.20",*hosts[4:],"192.0.2.7"]))
            def cancel_replacement(dialog):
                assert "추가 1대" in dialog.message and "등록 삭제 1대" in dialog.message
                assert "해제될 표시 그룹 1개" in dialog.message
                dialog.dismiss()
            page.once("dialog",cancel_replacement)
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and
                                      r.request.post_data_json.get("action")=="preview_roster_replacement") as preview:
                page.locator("#save").click()
            assert preview.value.status==200
            assert preview.value.json()["counts"]["lost_groups"]==1
            assert profiles.list()==after_add and retained_rows()==retained
            assert profiles.display_groups()["groups"]==groups
            assert not any(a in ("configure","configure_start") for a in post)
            assert not devices.monitor.requests

            # Hold the exact remove request as sent by the sorted first tab,
            # let a second tab change the roster, then forward the stale action.
            second=browser.new_page()
            enter(second,url,key)
            page.reload()
            enter(page,url,key)
            expect(rows).to_have_count(7)
            page.get_by_label("표 정렬 (표시만 변경)").select_option("name-desc")
            page.locator("#slot").select_option(added.id)
            remove=page.locator("#remove")
            expect(remove).to_be_enabled()
            revision=page.evaluate("snapshot.observation_scope_revision")
            stale_requests=[]
            def interleave(route):
                body=route.request.post_data_json
                if body.get("action")!="remove":
                    route.continue_()
                    return
                assert body=={"action":"remove","id":added.id,"host":added.host,"revision":revision}
                stale_requests.append(body)
                changed=second.request.post(url.rstrip("/")+"/api/desktop/devices",
                     data=json.dumps({"action":"append_devices","hosts":["192.0.2.8"],"revision":revision}),
                     headers={"Origin":url.rstrip("/"),"X-AWQM-Settings":key,"Content-Type":"application/json"})
                assert changed.status==200, changed.text()
                route.continue_()
            def remove_response(reply):
                return (reply.url.endswith("/api/desktop/devices") and reply.request.method=="POST"
                        and reply.request.post_data_json.get("action")=="remove")
            page.route("**/api/desktop/devices",interleave)
            page.once("dialog",lambda dialog: dialog.accept())
            with page.expect_response(remove_response) as stale_response:
                remove.click()
            assert stale_response.value.status==400 and len(stale_requests)==1
            page.unroute("**/api/desktop/devices",interleave)
            assert added in profiles.list() and len(profiles.list())==8
            assert retained_rows()==retained and profiles.display_groups()["groups"]==groups
            expect(rows).to_have_count(8)
            page.get_by_label("표 정렬 (표시만 변경)").select_option("name-asc")
            page.locator("#slot").select_option(added.id)
            expect(remove).to_be_enabled()
            page.once("dialog",lambda dialog: dialog.accept())
            with page.expect_response(remove_response) as fresh_response:
                remove.click()
            assert fresh_response.value.status==200
            expect(rows).to_have_count(7)
            assert profiles.list()[:6]==original and profiles.list()[-1].host=="192.0.2.8"
            assert retained_rows()==retained
            assert profiles.display_groups()["groups"]==groups
            assert not devices.monitor.requests
    print("Desktop six-to-seven additive save; per-line validation; stale scope rejected; MM cancel/commit; canceled 4+2 roster replacement; stale sorted deletion rejected and fresh exact deletion; other rows/groups/account unchanged")


if __name__=="__main__":
    main()
