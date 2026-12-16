"""Real AP list snapshot consistency (not the historical/detector or personal model)."""
from base64 import urlsafe_b64encode
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.rf_quality_policy import RFQualityPolicy, save_rf_quality_policy
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_ap_mode


def fixture(store, now):
    for idx, (name, util, interf) in enumerate((("AP-A-UTIL",78,2),("AP-Z-INTERF",20,8)), 1):
        ap = f"fixture:02:00:00:00:00:{idx:02x}"
        store.save(Radio(ap+":0",ap,name,"WLC-1","5GHz",44,now,util,interf,-94,15,
                         source="aos8-cli-unvalidated"))
    view = DiagnosticView(store, lambda: now, key=b"ap-rf-readmodel")
    pipeline = {"mode":"standard","generation":1,"connected":True,"commands":{"show ap radio-summary":{
        "status":"success","last_success_at":now,"last_success_generation":1,"sample_interval":60,"scheduled_interval":60}}}
    view.publish({"radio_observation":{"controllers":{"WLC-1":{"pipeline":pipeline,"strict_fresh":True,
        "identified_count":2,"last_db_commit_at":now}},"coherent_controllers":1,"expected_controllers":1}}, current=[])
    return view


def run(page, root, view, token=None):
    read_js = """async ({query, token}) => {
        const source="/api/observations/aps?"+query;
        const response=token ? await fetch("/api/desktop/analysis", {
            method:"POST",headers:{"Content-Type":"application/json","X-AWQM-Settings":token},
            body:JSON.stringify({source})
        }) : await fetch(source,{headers:{"X-AWQM-View":document.body.dataset.sessionView}});
        if(!response.ok)throw Error(String(response.status));
        return response.json();
    }"""
    def get(query="sort=severity"):
        return page.evaluate(read_js, {"query":query,"token":token})

    def readings(reply):
        return [(row["ap_name"],row["operator_reading"]["level"]) for row in reply["rows"]]

    initial=get()
    assert initial["rf_reference"]["state"] == "standard", initial.get("rf_reference")
    assert readings(initial) == [("AP-A-UTIL","danger"),("AP-Z-INTERF","normal_reference")], readings(initial)
    before_order=urlsafe_b64encode(b"".join(bytes.fromhex(r["id"]) for r in initial["rows"])).decode().rstrip("=")
    previous=initial["rf_reference"]["basis"]
    saved=save_rf_quality_policy(root,RFQualityPolicy(util_watch=80,util_danger=95,interf_watch=4,interf_danger=7))
    rotated=get(f"sort=severity&observed_order={before_order}&rf_basis={previous}")
    assert rotated["rf_reference"]["basis"] == saved.policy_version
    assert readings(rotated) == [("AP-Z-INTERF","danger"),("AP-A-UTIL","normal_reference")], readings(rotated)
    attention=get("sort=severity&quick=attention")
    assert readings(attention) == [("AP-Z-INTERF","danger")]
    assert (attention["operator_summary"]["danger"],attention["operator_summary"]["watch"])==(1,0)
    # The literal numeric query remains literal, not an unlabeled configurable danger rule.
    assert readings(get("sort=severity&quick=high_utilization")) == [("AP-A-UTIL","normal_reference")]
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "ap")
    note=page.locator("[data-ap-rf-reference]")
    expect(note).to_contain_text("간섭률 4/7% 이상")
    expect(note).to_contain_text("현재 Radio 관측")
    original_clock=view.clock
    with patch.object(view,"clock",return_value=original_clock()+21):
        delayed=get()
        assert not delayed["available"]
        assert all(level is None for _,level in readings(delayed))
        assert delayed["rf_reference"]["basis"]==saved.policy_version
    (root/"config"/"rf-quality-policy.json").write_text('{"version": 1}', encoding="utf-8")
    invalid=get()
    assert invalid["rf_reference"]=={"state":"unverified","basis":"unverified","sample":"current_radio_observation","thresholds":None}
    assert len(invalid["rows"]) == 2 and all(level is None for _,level in readings(invalid))
    assert get("sort=severity&quick=attention")["operator_summary"]["danger"] is None
    page.reload()
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page,"ap")
    expect(page.locator("[data-ap-rf-reference]")).to_contain_text("주의·위험 평가를 보류합니다.")


def main():
    executable=os.environ.get("AWQM_TEST_CHROMIUM")
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        now=int(time())
        with Store(root/"for-desktop",mode="diagnostic") as store, server(root/"desktop") as (url,key,devices), pw.chromium.launch(executable_path=executable) as browser:
            view=fixture(store,now)
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page()
                page.goto(url+"#settings="+key)
                run(page,devices.profiles.root,view,key)
                assert not devices.monitor.requests
        with Store(root/"svcstate"/"data",mode="diagnostic") as store:
            view=fixture(store,int(time()))
            with service_fixture(root/"https",view) as (url,cert), pw.chromium.launch(executable_path=executable,
                    args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"operator")
                run(page,root/"svcstate",view)
    print("AP route shared RF snapshot grade/filter/order, literal cutoff, bounded stale and malformed preservation verified in Desktop and HTTPS")


if __name__=="__main__":
    main()
