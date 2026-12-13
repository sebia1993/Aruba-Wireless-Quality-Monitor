"""Check independent association/RF peaks after explicit hourly overview expansion."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.operator_hourly_rf import kst_day
from awqm.model import Radio
from awqm.search_filters import maintenance_id
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_overview_history_lazy import path_of
from tools.ui3_weekly_rf import assert_local_png
from tools.ui3_wlc_scope_tabs import synthetic_view


def verify(page, anchor, now):
    page.set_default_timeout(7000)
    reads = []
    history_reads=[]
    page.on("request", lambda req: history_reads.append(req) if path_of(req)=="/api/history" else None)
    page.on("request", lambda req: reads.append(req) if path_of(req)=="/api/rf/hourly" else None)
    panel=page.locator("#operator-overview-history")
    expect(panel.locator(".operator-daily-peaks")).to_have_count(0)
    assert not reads
    panel.locator("summary").first.press("Enter")
    badge=panel.locator(".operator-daily-peaks")
    expect(badge).to_contain_text("오늘 고유 단말 최대 12대")
    expect(badge).to_contain_text("10:09:52 KST")
    expect(badge).to_contain_text("오늘 최고 채널 사용률 96% · POPULATED-AP")
    expect(badge).to_contain_text("10:09:28 KST")
    expect(badge).to_contain_text("원인 미확정")
    expect(badge).not_to_contain_text("EXCLUDED-AP")
    assert len(reads)==1
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    with page.expect_request(lambda req:path_of(req)=="/api/history") as hit:
        badge.get_by_role("button",name="최고 사용률 전후 30분").click()
    req=hit.value
    query=urlsplit(req.post_data_json["source"] if req.method=="POST" else req.url).query
    assert parse_qs(query)=={"id":[anchor],"controller":["WLC-1"],"resolution":["raw"],
                             "start":[str(now-1832)],"end":[str(now+1768)]}
    focus=page.locator("#detailBody .radio-history-focus")
    expect(focus.get_by_role("heading",name="최고 사용률 전후 30분")).to_be_visible()
    expect(focus.locator("svg")).to_be_visible()
    expect(focus).to_contain_text("같은 Radio·WLC")
    chart=focus.locator(".history-chart svg")
    chart.scroll_into_view_if_needed()
    coords=chart.evaluate("""svg=>[270,530].map(x=>{
      const p=new DOMPoint(x,80).matrixTransform(svg.getScreenCTM());return [p.x,p.y];
    })""")
    reads_before_drag=len(history_reads)
    page.mouse.move(*coords[1]);page.mouse.down();page.mouse.move(*coords[0],steps=8);page.mouse.up()
    selected=focus.locator(".operator-range-stats")
    expect(selected).to_contain_text("평균 70%")
    expect(selected).to_contain_text("최대 96%")
    expect(selected).to_contain_text("2개")
    expect(selected).to_contain_text("KST")
    assert len(history_reads)==reads_before_drag
    focus.get_by_text("시각을 입력해 구간 분석",exact=True).click()
    focus.get_by_role("button",name="구간 선택 해제").click()
    expect(selected).to_contain_text("차트의 가로 구간")
    focus.get_by_role("button",name="이 구간의 평균·최대").press("Enter")
    expect(selected).to_contain_text("최대 96%")
    assert len(history_reads)==reads_before_drag
    png=focus.get_by_role("button",name="추세 PNG 저장")
    expect(png).to_be_visible()
    assert_local_png(page,png,("POPULATED-AP","WLC-1","KST","사용률","96%"))
    assert len(reads)==1
    page.locator("#detail #close").click()
    with page.expect_request(lambda req:path_of(req)=="/api/rf/hourly") as hit:
        badge.get_by_role("button",name="최다 단말 전후 30분").click()
    req=hit.value
    query=urlsplit(req.post_data_json["source"] if req.method=="POST" else req.url).query
    assert parse_qs(query)=={"client_focus_at":[str(now-8)]}
    client=page.locator("#detailBody .client-peak-focus")
    expect(client.get_by_role("heading",name="최다 단말 전후 30분")).to_be_visible()
    expect(client.locator("svg circle")).to_have_count(1)
    expect(client).to_contain_text("미측정")
    client.locator("summary").click()
    expect(client.get_by_role("cell",name="12대",exact=True)).to_be_visible()
    assert len(reads)==2
    page.locator("#detail #close").click()
    with page.expect_request(lambda req:path_of(req)=="/api/rf/hourly") as hit:
        badge.get_by_role("button",name="최근 30일 단말 최고치 비교").click()
    req=hit.value
    query=urlsplit(req.post_data_json["source"] if req.method=="POST" else req.url).query
    assert parse_qs(query)=={"client_peak_days":["30"]}
    compare=panel.locator("#operator-client-peak-comparison")
    expect(compare).to_contain_text("오늘 12대")
    expect(compare).to_contain_text("이전 30일 관측 최고 20대")
    expect(compare).to_contain_text("관측 1/30일")
    expect(compare).to_contain_text("-8대")
    assert len(reads)==3


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        now=kst_day(int(view.clock()))+36000+600
        view.clock=lambda:now
        fixed=datetime.fromtimestamp(now,timezone.utc)
        scope=("WLC-1","WLC-2")
        view.registered_controllers=scope
        physical="lab:02:00:00:00:aa:05"
        radio=Radio(physical+":0",physical,"POPULATED-AP","WLC-1","5GHz",44,now-32,96,24,-98,
                    source="aos8-cli-unvalidated")
        view.store.save(replace(radio,observed_at=now-152,utilization=44))
        view.store.save(radio)
        anchor=view.token(radio.radio_id)
        def sample(stamp,users):
            return {"expected_controllers":2,"cohort_controllers":list(scope),
                "cohort_active_clients":users,"cohort_observed_at":stamp-8,"cohort_newest_observed_at":stamp-3,
                "controllers":{slot:{"snapshot":{"connected":True,"status":"success","generation":1,
                    "last_success_generation":1,"last_success_at":at},"active_clients":max(1,users-1)}
                    for slot,at in zip(scope,(stamp-8,stamp-3))}}
        past=now-86400
        view.operator_daily_clients.ingest(past,scope,sample(past,20),{"available":True,"published_at":past})
        view.publish({"client_count":sample(now,12)},[(radio.radio_id,now-32)])
        view.operator_hourly_rf.ingest(now,[(maintenance_id(view,physical),{"controller":"WLC-1","band":"5GHz",
            "id":anchor,"ap_name":"POPULATED-AP","utilization":96,"interference":24,"noise":-98,"observed_at":now-32}),
            ("bad",{"controller":"WLC-9","band":"5GHz","ap_name":"EXCLUDED-AP",
             "utilization":100,"interference":24,"noise":-98,"observed_at":now-32})])
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":390,"height":840})
                page.clock.set_fixed_time(fixed)
                page.goto(url+"#settings="+token)
                verify(page,anchor,now)
            assert not devices.monitor.requests
        targets=[SimpleNamespace(id=slot,ip=f"192.0.2.{i}") for i,slot in enumerate(scope,1)]
        with service_fixture(root/"service",view,service_targets=targets) as (url,cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            page=browser.new_page(viewport={"width":1200,"height":850})
            page.clock.set_fixed_time(fixed)
            login(page,url,"operator")
            verify(page,anchor,now)
    print("Daily independent peaks PASS: Desktop and HTTPS only after explicit existing hourly read")


if __name__=="__main__":
    main()
