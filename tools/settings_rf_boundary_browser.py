"""Prove the saved RF policy and current AP reference boundaries in one Desktop session."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from playwright.sync_api import expect, sync_playwright
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.rf_quality_policy import RFQualityPolicy, load_rf_quality_policy, save_rf_quality_policy
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.settings_rf_readback_browser import panel, save
from tools.ui3_routes import open_ap_mode


def main():
    cases=[("UTIL-75",75,1,-94),("NF-80",2,1,-80),("NF-79",2,1,-79),
           ("ZERO-PAIR",0,0,-79),("MISSING-UTIL",None,0,-79)]
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        with Store(root/"fixture",mode="diagnostic") as store, server(root/"desktop") as (url,key,devices), pw.chromium.launch(
                executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
            devices.profiles.configure_shared("fixture","not-used",False,["192.0.2.1"])
            state=devices.profiles.root
            before=save_rf_quality_policy(state,RFQualityPolicy(util_danger=80,zone_watch_pct=7,
                                                               zone_danger_pct=13,long_sustained_seconds=800))
            now=int(time())
            for i,(name,u,interf,nf) in enumerate(cases,1):
                ap=f"fixture:02:00:00:00:00:{i:02x}"
                store.save(Radio(ap+":0",ap,name,"WLC-1","5GHz",44,now,u,interf,nf,10,
                                 source="aos8-cli-unvalidated"))
            view=DiagnosticView(store,lambda:now,key=b"rf-boundary-fixture")
            pipeline={"mode":"standard","generation":1,"connected":True,"commands":{"show ap radio-summary":{
                "status":"success","last_success_at":now,"last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}
            view.publish({"radio_observation":{"controllers":{"WLC-1":{"pipeline":pipeline,"strict_fresh":True,
                "identified_count":len(cases),"last_db_commit_at":now}},"coherent_controllers":1,"expected_controllers":1}},current=[])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                edit=panel(page)
                edit.locator('input[name="util_danger"]').fill("75")
                save(edit)
                expect(edit.get_by_role("status")).to_contain_text("품질 기준 저장 확인")
                after=load_rf_quality_policy(state)
                assert after.util_danger==75
                assert (after.zone_watch_pct,after.zone_danger_pct,after.long_sustained_seconds)==(
                    before.zone_watch_pct,before.zone_danger_pct,before.long_sustained_seconds)
                page.locator('#nav [data-view="observations"]').click()
                open_ap_mode(page,"ap")
                expect(page.locator("[data-ap-rf-reference]")).to_contain_text("75%")
                rows=page.locator('table[data-column-schema="obs-ap"] tbody tr')
                def row(name):
                    item=rows.filter(has=page.get_by_role("button",name=name,exact=True))
                    expect(item).to_have_count(1)
                    return item
                for name in ("UTIL-75","NF-80","NF-79","ZERO-PAIR","MISSING-UTIL"):
                    expect(row(name)).to_be_visible()
                result=page.evaluate("""async token=>{
                    const r=await fetch('/api/desktop/analysis',{method:'POST',headers:{
                        'Content-Type':'application/json','X-AWQM-Settings':token},
                        body:JSON.stringify({source:'/api/observations/aps'})});
                    if(!r.ok)throw Error(String(r.status)); return r.json();
                }""",key)
                assert result["rf_reference"]["basis"]==after.policy_version
                members={r["ap_name"]:r["operator_reading"] for r in result["rows"]}
                assert members["UTIL-75"]["level"]=="danger",members["UTIL-75"]
                assert members["NF-80"]["level"]=="watch",members["NF-80"]
                assert members["NF-79"]["level"]=="danger",members["NF-79"]
                assert members["ZERO-PAIR"]["utilization"]==members["ZERO-PAIR"]["interference"]==0
                assert members["ZERO-PAIR"]["reference_candidate_count"]==0
                assert members["MISSING-UTIL"]["utilization"] is None
                expect(row("ZERO-PAIR").get_by_text("0%",exact=True).first).to_be_visible()
                expect(row("MISSING-UTIL").get_by_text("장비 미보고",exact=True)).to_be_visible()
                assert members["MISSING-UTIL"]["reference_candidate_count"]==1
                assert not devices.monitor.requests
    print("N-T05 single Desktop session: real policy save, preserved zone values, 75%/NF boundaries and measured zero vs missing in current AP table")


if __name__=="__main__":
    main()
