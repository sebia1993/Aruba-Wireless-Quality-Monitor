"""N04 detailed NOC joined journey using committed synthetic Radio snapshots."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect,sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.desktop_http_fixture import server


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        stamp=int(time())-20
        with Store(root/"data",mode="diagnostic") as store, server(root/"desktop") as (url,key,devices), \
                pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            view=DiagnosticView(store,lambda:stamp)
            def publish(clients):
                nonlocal stamp
                stamp+=1
                ap="test:02:00:00:00:00:00"
                row=Radio(f"{ap}:0",ap,"FIXTURE-AP","WLC-1","5GHz",44,stamp,80,2,-96,clients,
                          source="aos8-cli-unvalidated")
                store.save_batch([row])
                pipeline={"mode":"standard","generation":1,"connected":True,"commands":{
                    "show ap radio-summary":{"status":"success","last_success_at":stamp,
                        "last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}
                view.publish({"coherent_controllers":1,"expected_controllers":1,"radio_observation":{
                     "controllers":{"WLC-1":{"pipeline":pipeline,"strict_fresh":True,
                                       "identified_count":1,"last_db_commit_at":stamp}}}},[(row.radio_id,stamp)])
            real_overview=devices.operations.overview
            def overview(view_arg,filters):
                data=real_overview(view_arg,filters)
                data["rf_clusters"]={"published_at":stamp,"groups":[
                    dict(group=gid,label=label,confirmed_members=1,observed_members=1,registered_controllers=2)
                    for gid,label in (("g-east","FIXTURE-EAST"),("g-west","FIXTURE-WEST"))]}
                return data
            with patch.object(devices.operations.diagnostics,"view",return_value=view), \
                 patch.object(devices.operations,"overview",side_effect=overview):
                publish(1)
                page=browser.new_page(viewport={"width":1366,"height":768})
                page.goto(url+"#settings="+key)
                page.locator("#noc-mode").click()
                page.locator("#noc-detail-mode").click()
                pin=page.get_by_label("NOC 고정 RF 클러스터",exact=True)
                band=page.get_by_label("클러스터 RF 요약 대역",exact=True)
                pause=page.get_by_role("button",name="화면 갱신 일시 중지",exact=True)
                resume=page.get_by_role("button",name="화면 갱신 재개",exact=True)
                expect(pin).to_be_visible()
                band.select_option("2.4GHz")
                expect(band).to_have_value("2.4GHz")
                pin.select_option("g-west")
                def sections():
                    expect(page.locator(".rf-cluster-card[data-pinned=true]")).to_contain_text("FIXTURE-WEST")
                    expect(page.locator(".radio-attention-panel")).to_be_visible()
                    expect(page.get_by_text("대역별 Radio 분포",exact=True)).to_be_visible()
                    expect(band).to_have_value("2.4GHz")
                    expect(pin).to_have_value("g-west")
                sections()
                last=page.locator("#last-published")
                before=last.text_content()
                intercepted=[]
                def delay(route):
                    request=route.request
                    if request.method=="POST" and urlsplit(
                            request.post_data_json.get("source","")).path=="/api/operations/overview" and not intercepted:
                        intercepted.append((route,route.fetch()))
                    else:
                        route.continue_()
                page.route("**/api/desktop/analysis",delay)
                publish(2)
                page.evaluate("() => { void window.awqmRefreshOverview(); }")
                expect(page.locator("#content")).to_have_attribute("aria-busy","true")
                for _ in range(30):
                    if intercepted:break
                    page.wait_for_timeout(20)
                assert intercepted,"did not acquire an in-flight real overview response"
                pause.click()
                route,response=intercepted[0]
                route.fulfill(response=response)
                expect(resume).to_be_visible()
                expect(last).to_have_text(before)
                publish(3)
                assert view.meta["published_at"]==stamp, "synthetic collector stopped with screen"
                page.evaluate("() => { void window.awqmRefreshOverview(); }")
                sections()
                expect(last).to_have_text(before)
                resume.click()
                expect(pause).to_be_visible()
                expect(last).not_to_have_text(before)
                sections()
                page.get_by_role("button",name="전체 화면 종료",exact=True).click()
                expect(page.locator("#heading")).not_to_have_text("NOC 상황판")
                assert page.evaluate("() => !document.fullscreenElement")
                print("N04 joined: committed while paused, dropped in-flight frame, resumed latest, 3 areas/pin/band retained, fullscreen returned")


if __name__=="__main__":
    main()
