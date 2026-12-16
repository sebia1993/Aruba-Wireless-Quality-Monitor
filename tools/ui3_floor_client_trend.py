"""Explicit area chart acceptance through real Desktop and HTTPS routes."""
from tools.ui3_routes import open_ap_mode
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.ap_client_surge import APClientSurgeHistory
from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.radio_observation_status import RADIO_COMMAND
from awqm.operator_floor_clients import FloorClientHistory, complete_area_counts
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture

WLC, HOST = "WLC-1", "192.0.2.1"
MON = int(datetime.fromisoformat("2026-12-14T00:00:00+09:00").timestamp())
NOW = MON+4*3600+20
ROUTE = "/api/observations/area-client-trend"
WEEK_ROUTE = "/api/observations/area-client-week"
CAP_ROUTE = "/api/observations/ap-capacity-candidates"
STABILITY_ROUTE = "/api/observations/ap-weekly-stability"


def exercise(page, *, desktop):
    page.set_default_timeout(6000)
    page.set_viewport_size({"width":390,"height":820})
    reads=[]
    week_reads=[]
    cap_reads=[]
    stability_reads=[]
    def record(req):
        path=json.loads(req.post_data).get("source","") if (
            desktop and req.url.endswith("/api/desktop/analysis") and req.post_data) else req.url
        if ROUTE in path:
            reads.append(path)
        if WEEK_ROUTE in path:
            week_reads.append(path)
        if CAP_ROUTE in path:
            cap_reads.append(path)
        if STABILITY_ROUTE in path:
            stability_reads.append(path)
    page.on("request",record)
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "ap")
    page.get_by_role("button",name="구역별 묶기",exact=True).click()
    group=page.locator(".operator-area-group").filter(has_text="LAB-3F")
    button=group.get_by_role("button",name="구역 전체 단말 추이 보기")
    expect(button).to_be_visible()
    assert not reads
    button.click()
    drawer=page.locator("#operator-floor-client-trend")
    expect(drawer).to_contain_text("LAB-3F")
    expect(drawer).to_contain_text("KST")
    expect(drawer).to_contain_text("미측정")
    svg=drawer.locator("svg")
    expect(svg).to_be_visible()
    expect(svg.locator("circle")).to_have_count(7)
    expect(svg.locator(".floor-client-segment")).to_have_count(4)
    assert svg.evaluate("(e)=>e.getBoundingClientRect().width<=window.innerWidth")
    drawer.get_by_text("관측값 표 보기",exact=True).click()
    expect(drawer.locator("tbody tr")).to_have_count(7)
    expect(drawer.locator("tbody tr").first).to_contain_text("0대")
    assert len(reads)==1
    assert "02:00:00:00:aa:" not in drawer.inner_text()
    page.keyboard.press("Escape")
    expect(drawer).not_to_be_visible()
    assert not week_reads
    group.get_by_role("button",name="이번 주·지난주 구역 증감 순위").click()
    week=page.locator("#operator-floor-client-week")
    expect(week).to_contain_text("공통 관측 3/4시간")
    expect(week).to_contain_text("KST")
    expect(week).to_contain_text("LAB-3F")
    expect(week).to_contain_text("+3대")
    expect(week).to_contain_text("LAB-4F")
    expect(week).to_contain_text("−3대")
    assert len(week_reads)==1
    assert "02:00:00:00:aa:" not in week.inner_text()
    page.keyboard.press("Escape")
    expect(week).not_to_be_visible()
    assert not cap_reads
    page.locator("#obs-tab-wlc").click()
    page.locator('table[data-column-schema="obs-wlc"]').get_by_role("button",name=WLC,exact=True).click()
    panel=page.locator("#operator-ap-capacity")
    expect(panel).to_be_visible()
    assert not cap_reads
    panel.get_by_role("button",name="교체·증설 검토 후보 보기").click()
    expect(panel).to_contain_text("LAB-3F-01")
    expect(panel).to_contain_text("AP-535")
    expect(panel).to_contain_text("77대")
    expect(panel).to_contain_text("장비 교체 필요를 확정하지 않습니다")
    expect(panel.locator("tbody tr")).to_have_count(1)
    assert len(cap_reads)==1
    assert "02:00:00:00:aa:" not in panel.inner_text()
    assert not stability_reads
    stability=page.locator("#operator-ap-weekly-stability")
    stability.get_by_role("button",name="주간 안정성 점수 보기").click()
    expect(stability).to_contain_text("LAB-3F-01")
    expect(stability).to_contain_text("58점")
    expect(stability).to_contain_text("3/7일")
    expect(stability).to_contain_text("1/4대")
    expect(stability.locator("tbody tr")).to_have_count(1)
    assert len(stability_reads)==1
    assert "02:00:00:00:aa:" not in stability.inner_text()


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        with Store(root/"observation",mode="diagnostic") as store:
            inv=[]
            for i in (1,2,3,4):
                mac=f"02:00:00:00:aa:{i:02x}"
                name=f"LAB-{3 if i<3 else 4}F-{i:02}"
                inv.append(dict(mac=mac,name=name,ip=f"192.0.2.{i+100}",switch_ip=HOST,model="AP-535"))
            clock=[NOW]
            view=DiagnosticView(store,lambda:clock[0],selected_controllers=(WLC,))
            for day,util in ((MON-3*86400+120,25),(MON-2*86400+120,25),(MON-86400+120,85),(NOW,25)):
                clock[0]=day
                reports=[]
                for row in inv:
                    physical="lab:"+row["mac"]
                    radio=Radio(physical+":0",physical,row["name"],WLC,"5GHz",44,day,util,12,-90,
                                source="aos8-cli-unvalidated")
                    store.save(radio)
                    reports.append((radio.radio_id,day))
                info={"strict_fresh":True,"identified_count":4,"unidentified_count":0,"raw_service_count":4,
                      "db_status":"committed","last_db_commit_at":day,
                      "pipeline":{"connected":True,"generation":1,"radio_worker_instance":"fixture",
                                  "commands":{RADIO_COMMAND:{"status":"success","last_success_at":day,
                                          "last_success_generation":1,"sample_interval":60}}}}
                view.publish({"coherent_controllers":1,"expected_controllers":1,
                              "radio_observation":{"controllers":{WLC:info}}},reports)
            history=FloorClientHistory()
            week=7*86400
            for offset,counts in (
                 (week+4*3600+15,(0,0,6,2)),(week+3*3600+15,(2,3,3,4)),
                 (week+2*3600+15,(1,3,5,4)),
                 (4*3600+15,(3,0,2,3)),(3*3600+15,(3,5,2,2)),(2*3600+15,(4,3,2,4)),
                 (5,(8,2,2,3))):
                values={r["mac"]:(((r["name"],r["ip"],((0,"5GHz"),)),r["model"]),n)
                        for r,n in zip(inv,counts)}
                history.record(complete_area_counts(inv,values,HOST),2*week-offset,NOW-offset)

            def read(label,members):
                return history.trend(label,NOW,expected_members=members)
            capacity=APClientSurgeHistory()
            for n, at in ((0,MON-3*86400+120),(65,MON-2*86400+120),(77,MON-86400+120),(12,NOW-5)):
                r=inv[0]
                sample=((r["name"],r["ip"],((0,"5GHz"),)),r["model"])
                capacity.record({r["mac"]:(sample,n)},at-MON+8*86400,observed_at=at)
            def candidates(allowed,threshold):
                return capacity.capacity_candidates(allowed,NOW,threshold)
            def stability(allowed):
                status={MON-3*86400:(False,False),MON-2*86400:(False,False),MON-86400:(True,True)}
                clients={MON-3*86400:0,MON-2*86400:65,MON-86400:77}
                r=inv[0]
                return {r["mac"]:(status,clients)} if r["mac"] in allowed else {}
            def weekly(groups):
                return history.weekly(groups,NOW)
            with server(root/"desktop") as (base,grant,devices),pw.chromium.launch() as browser:
                devices.profiles.configure_shared("fixture","fixture-only",False,[HOST])
                devices.monitor.ap_floor_clients=lambda slot,label,members,**_: read(label,members) if slot==WLC else None
                devices.monitor.ap_floor_client_week=lambda slot,groups,**_: weekly(groups) if slot==WLC else None
                devices.monitor.ap_capacity_candidates=lambda slot,allowed,threshold,**_: (
                    candidates(allowed,threshold) if slot==WLC else None)
                devices.monitor.ap_weekly_stability_sources=lambda slot,allowed,**_: (
                    stability(allowed) if slot==WLC else None)
                with patch.object(devices.operations.diagnostics,"view",return_value=view), patch.object(
                    devices.profiles,"host_key_fingerprints",return_value={HOST:"synthetic-fixture"}):
                    page=browser.new_page()
                    page.goto(base+"#settings="+grant)
                    expect(page.locator("#nav")).to_be_visible()
                    exercise(page,desktop=True)
                assert not devices.monitor.requests
            with service_fixture(root/"service",view,service_targets=[SimpleNamespace(id=WLC,ip=HOST)],
                    workers={WLC:SimpleNamespace(ap_floor_clients=read,ap_floor_client_week=weekly,ap_capacity_candidates=candidates,
                                               ap_weekly_stability_sources=stability)}) as (url,cert),pw.chromium.launch(
                        args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page()
                login(page,url,"operator")
                exercise(page,desktop=False)
    print("AP client analysis PASS: explicit Desktop/HTTPS area trend, weekly rank, repeated capacity candidates and four-source stability")


if __name__=="__main__":
    main()
