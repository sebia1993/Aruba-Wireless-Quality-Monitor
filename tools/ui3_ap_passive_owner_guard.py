"""Verify the passive AP owner guard against real synthetic SQLite publications."""
from tools.ui3_routes import open_all_ap, open_ap_equipment
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import os
import time
from dataclasses import replace
from playwright.sync_api import expect,sync_playwright
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from awqm.radio_observation_status import RADIO_COMMAND
from tools.browser_validation import fixture_spki,login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_ap_mode

def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        now=[int(time.time())]
        peer="fixture:02:00:00:00:00:02"
        physical="fixture:02:00:00:00:00:01"
        a=Radio(physical+":0",physical,"Same-display-AP","WLC-A","5GHz",36,now[0],35,4,-96,11,source="aos8-cli-unvalidated")
        duplicate=replace(a,radio_id=peer+":0",ap_id=peer,controller="WLC-A",clients=91)
        with Store(root/"store",mode="diagnostic") as store:
            view=DiagnosticView(store,lambda:now[0])
            def publish(current):
                store.save_batch([current,replace(duplicate,observed_at=now[0])])
                slots={owner:dict(strict_fresh=True,identified_count=(2 if owner=="WLC-A" and current.controller=="WLC-A" else 1),
                       unidentified_count=0,raw_service_count=1,db_status="committed",last_db_commit_at=now[0],
                       pipeline=dict(connected=True,generation=1,radio_worker_instance="fixture",commands={RADIO_COMMAND:
                         dict(status="success",last_success_at=now[0],last_success_generation=1,sample_interval=60,scheduled_interval=60)}))
                       for owner in ("WLC-A","WLC-B")}
                view.publish({"radio_observation":{"controllers":slots}},[(a.radio_id,now[0]),(duplicate.radio_id,now[0])])
            publish(a)
            ids=[SimpleNamespace(id=x,ip="192.0.2."+str(i+1)) for i,x in enumerate(("WLC-A","WLC-B"))]
            ap=view.token("obs-ap\0"+physical)
            peer_token=view.token("obs-ap\0"+peer)
            with service_fixture(root/"service",view,service_targets=ids) as (url,cert), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page(ignore_https_errors=True)
                cdp=page.context.new_cdp_session(page)
                cdp.send("Network.enable")
                events=[]
                detail=[]
                def event(info):
                    try:
                        data=json.loads(info["data"])
                        if data.get("type")=="publication":
                            events.append(data.get("revision"))
                    except (KeyError, ValueError):
                        pass
                cdp.on("Network.eventSourceMessageReceived",event)
                page.on("request",lambda request: detail.append(request.url)
                        if "/api/observations/ap?" in request.url else None)
                login(page,url,"operator")
                page.locator("#nav [data-view=observations]").click()
                open_ap_mode(page,"ap")
                open_all_ap(page)
                cell=page.locator(f'[data-physical-ap="{ap}"]')
                expect(cell).to_have_text(a.ap_name)
                cell.click()
                out=page.locator("#detailBody")
                expect(out.locator(".ap-detail-heading")).to_contain_text("WLC-A")
                baseline=len(detail)
                open_ap_equipment(page)
                memo=out.get_by_role("textbox",name="현장 메모")
                memo.fill("Fixture draft retained")
                def publish_same():
                    now[0]+=1
                    publish(replace(a,observed_at=now[0]))
                heading=out.locator(".ap-detail-heading")
                def check_no_change():
                    expect(heading).to_contain_text("WLC-A")
                    expect(heading).not_to_contain_text("담당 WLC 변경")
                    expect(memo).to_have_value("Fixture draft retained")
                    expect(out.get_by_role("button",name="소속 WLC 수집 진단")).to_be_enabled()
                    assert len(detail)==baseline
                api_list="**/api/observations/aps?*"
                with page.expect_response(lambda r:"/api/observations/aps?" in r.url and r.ok,timeout=15000):
                    publish_same()
                check_no_change()
                def no_matching_row(route):
                    fetched=route.fetch()
                    data=fetched.json()
                    data["rows"]=[row for row in data["rows"] if row["id"]!=ap]
                    route.fulfill(response=fetched,json=data)
                page.route(api_list,no_matching_row)
                with page.expect_response(lambda r:"/api/observations/aps?" in r.url and r.ok,timeout=15000):
                    publish_same()
                page.unroute(api_list,no_matching_row)
                check_no_change()
                def list_failure(route):
                    route.fulfill(status=503,json={"error":"fixture unavailable"})
                page.route(api_list,list_failure)
                with page.expect_response(lambda r:"/api/observations/aps?" in r.url and r.status==503,timeout=15000):
                    publish_same()
                page.unroute(api_list,list_failure)
                check_no_change()
                now[0]+=1
                newer=replace(a,observed_at=now[0],controller="WLC-B",channel=149,clients=22)
                with page.expect_response(lambda r: "/api/observations/aps?" in r.url and r.ok,timeout=15000):
                    publish(newer)
                assert events, "No natural SSE publication seen"
                page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
                api=page.evaluate("""async key=>{
                    const url=new URL('/api/observations/ap',location.href);
                    url.searchParams.set('id',key);
                    const r=await fetch(url,{headers:{'X-AWQM-View':document.body.dataset.sessionView}});
                    return {status:r.status, data:await r.json()};
                }""",ap)
                header=out.locator(".ap-detail-heading")
                state={"actual_publications":len(events),"auto_detail_requests":len(detail)-baseline-1,
                       "manual_followup_read":api["status"],"api_wlc":api["data"].get("controller"),
                       "drawer_visible":header.is_visible(),"drawer_owner_text":header.inner_text() if header.is_visible() else "",
                       "physical_device_calls":False}
                print(json.dumps(state),flush=True)
                assert api["status"]==200 and api["data"]["controller"]=="WLC-B", state
                expect(memo).to_have_value("Fixture draft retained")
                assert "담당 WLC 변경" in state["drawer_owner_text"] or not state["drawer_visible"], state
                expect(out.get_by_role("button",name="소속 WLC 수집 진단")).to_be_disabled()
                expect(out.get_by_role("button",name="발생 시각 전후 조회")).to_be_disabled()
                out.get_by_role("button",name="장애 이력·조치",exact=True).click()
                assert out.locator("#v15-manual-hang-panel").get_attribute("inert") is not None
                out.get_by_role("button",name="AP 요약으로 돌아가기",exact=True).click()
                with page.expect_response(lambda r: "/api/observations/ap?" in r.url and r.ok):
                    out.get_by_role("button",name="상세 다시 조회").click()
                expect(out.locator(".ap-detail-heading")).to_contain_text("WLC-B")
                expect(out.locator(".ap-detail-heading")).not_to_contain_text("담당 WLC 변경")
                expect(out.get_by_role("button",name="소속 WLC 수집 진단")).to_be_enabled()
                open_ap_equipment(page)
                expect(out.get_by_role("textbox",name="현장 메모")).to_have_value("Fixture draft retained")
                print("Old owner-bound controls inert or disabled; explicit re-read restored current confirmed owner.")


if __name__ == "__main__":
    main()
