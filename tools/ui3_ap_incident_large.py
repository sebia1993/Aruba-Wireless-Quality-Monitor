"""T07 actual synthetic 2,000 physical AP review cohort, no intercepted API."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from time import time
from datetime import datetime,timezone
import os
from playwright.sync_api import expect,sync_playwright
from awqm.model import Radio
from awqm.storage import Store
from awqm.diagnostic_view import DiagnosticView
from awqm.hang_store import HangStore
from tools.browser_device_validation import server


def main():
    now=int(time())-2
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        with Store(root/"data",mode="diagnostic") as store,server(root/"desktop") as (url,token,devices),pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            view=DiagnosticView(store,lambda:now)
            rows=[]
            for i in range(2000):
                owner="WLC-1" if i<1000 else "WLC-2"
                ap=f"fixture:02:00:00:00:{i//256:02x}:{i%256:02x}"
                rows.append(Radio(ap+":0",ap,f"LAB-AP-{i:04d}",owner,"5GHz",44,now,
                                  20,2,-96,7,source="aos8-cli-unvalidated"))
            for i in range(0,len(rows),1000):store.save_batch(rows[i:i+1000])
            pipeline={"mode":"standard","generation":1,"connected":True,"commands":{
                "show ap radio-summary":{"status":"success","last_success_at":now,
                    "last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}
            view.publish({"coherent_controllers":2,"expected_controllers":2,
                "radio_observation":{"controllers":{slot:{"pipeline":pipeline,"strict_fresh":True,
                   "identified_count":1000,"last_db_commit_at":now} for slot in ("WLC-1","WLC-2")}}},
                [(r.radio_id,now) for r in rows])
            led=store.stability
            led.configure({"enabled":True,"scopes":[dict(site="fixture",scope="east",
                controllers=["WLC-1","WLC-2"],skew=30,uptime_verified=False)]},
                version=0,actor="fixture",reason="synthetic",now=now-360)
            with led.write() as tx:
                tx.put("peers","east",dict(at=now,state="success",scope="east"))
                for i,r in enumerate(rows):
                    state="DOWN" if i<32 else "UNKNOWN" if i in (32,33) else "UP"
                    tx.put("watermarks",r.ap_id,dict(uid=r.ap_id,site="fixture",scope="east",
                        controller=r.controller,service="service",name=r.ap_name,at=now,state=state,
                        severity="warning" if state=="DOWN" else "normal",risk="R0",metrics={},
                        last_valid=now,deadline=now+600,started_at=now-300,
                        first_down=now-180 if state=="DOWN" else None))
                    if state=="DOWN":
                        tx.add("events",f"fixture-down-{i}",dict(at=now-180,uid=r.ap_id,
                            kind="STATE_DOWN",controller=r.controller,previous_at=now-240))
            hang=HangStore(store,clock=lambda:now)
            for i in (0,1):
                r=rows[i]
                case=hang.record_observation(dict(ap_key=r.ap_id,owner_wlc_ip="192.0.2.1",
                    cluster_group="fixture",session_gen="1",run_id=f"fixture-{i}",source_cmd="association",
                    radio_id=r.radio_id,observed_utc=now-120,observation_quality="OBSERVED",
                    entry_reason="H03_CLIENT_ANOMALY",stage="WATCH",evidence={"before":25,"after":3}))
                hang.operator_action(dict(request_id=f"fixture-impact-{i}",action_type="CONFIRM_IMPACT",
                    symptom_type="CONNECTION_FAILURE",incident_id=case,base_revision=hang.detail(case)["current_revision"],
                    action_utc=now-60),actor="fixture")
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":1366,"height":768})
                page.set_default_timeout(20000)
                page.clock.install(time=datetime.fromtimestamp(now+1,tz=timezone.utc))
                errors=[];page.on("pageerror",lambda error:errors.append(str(error)))
                page.goto(url+"#settings="+token)
                page.locator("#nav [data-view=observations]").click()
                expect(page.locator("#quality-all-count")).to_contain_text("2000")
                expect(page.locator("#quality-suspect-count")).to_contain_text("32")
                expect(page.locator("#quality-confirmed-count")).to_contain_text("2")
                expect(page.locator("#quality-unknown-count")).to_have_text("2대")
                expect(page.locator("#quality-normal-count")).to_have_text("1966대")
                names=page.locator("table[data-column-schema=obs-ap] [data-physical-ap]")
                expect(names).to_have_count(25)
                first=names.all_text_contents()
                page.locator("#content .pager").first.get_by_role("button",name="다음",exact=True).click()
                expect(names).to_have_count(7)
                second=names.all_text_contents()
                assert set(first+second)=={f"LAB-AP-{i:04d}" for i in range(32)},(len(first),len(second))
                page.locator("#nav [data-view=overview]").click()
                page.locator("#noc-mode").click()
                noc=page.locator(".operator-noc")
                impact=noc.get_by_role("region",name="서비스 영향 확인 장애")
                expect(impact).to_contain_text("LAB-AP-0000")
                expect(impact).to_contain_text("LAB-AP-0001")
                expect(impact).to_contain_text("사건 경과")
                items=noc.locator(".operator-noc-card")
                expect(items).to_have_count(12)
                expect(items.filter(has_text="LAB-AP-0000")).to_contain_text("관측 경과 3분")
                found=items.locator("strong").all_text_contents()
                next_page=noc.locator('[data-focus-key="noc-next"]')
                next_page.click();expect(noc).to_have_attribute("data-page","1");expect(items).to_have_count(12)
                found+=items.locator("strong").all_text_contents()
                expect(impact).to_contain_text("LAB-AP-0000")
                next_page.click();expect(noc).to_have_attribute("data-page","2");expect(items).to_have_count(8)
                found+=items.locator("strong").all_text_contents()
                expect(impact).to_contain_text("LAB-AP-0001")
                assert len(found)==len(set(found))==32
                assert set(found)=={f"LAB-AP-{i:04d}" for i in range(32)},found
                prev_page=noc.locator('[data-focus-key="noc-prev"]')
                prev_page.click();expect(noc).to_have_attribute("data-page","1")
                prev_page.click();expect(noc).to_have_attribute("data-page","0")
                noc.get_by_label("자동 넘김 간격",exact=True).select_option("15000")
                auto=noc.locator('[data-focus-key="noc-auto-turn"]')
                auto.click();expect(auto).to_have_attribute("aria-pressed","true")
                page.clock.fast_forward(15050)
                expect(noc).to_have_attribute("data-page","1")
                expect(impact).to_contain_text("LAB-AP-0000")
                expect(impact).to_contain_text("LAB-AP-0001")
                assert not errors,errors
                assert not devices.monitor.requests
                print("T07 real HTTP/browser: 2,000 AP, 32 review, 2 confirmed, 2 unavailable; AP 25+7, NOC 12+12+8, pinned impact; zero collector requests")


if __name__=="__main__":main()
