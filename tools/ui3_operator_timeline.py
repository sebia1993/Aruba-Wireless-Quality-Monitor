"""Desktop/HTTPS browser acceptance for explicit operational timeline reads."""
from tools.ui3_routes import open_all_ap, open_ap_mode, open_secondary, expand_incident_tools
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.operator_event_timeline import TimelineEvent, TimelineSource
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture

WLC, PEER = "WLC-1", "WLC-2"
HOST = "192.0.2.1"
AP = "lab:02:00:00:00:aa:01"
NOW = 1797228000
ROUTE = "/api/observations/event-timeline"
WEEKDAY_ROUTE="/api/observations/ap-client-weekdays"

def weekday(mac):
    from awqm.operator_hourly_rf import kst_day
    assert mac==AP.partition(":")[2]
    today=kst_day(NOW)
    return {"tz":"KST","basis":"same_owner_completed_days","start":today-7*86400,"end":today,
            "days":[{"weekday":i,"samples":2 if i<2 else 0,"average":[0,15][i] if i<2 else None}
                    for i in range(7)]}



def command(slot, *, now=None, **_):
    now=now or NOW
    return TimelineSource("partial", None, (
        TimelineEvent("firmware_change", now-2400, slot),
        TimelineEvent("command_delay", now-1800, slot, command="show cpuload"),
    ))


def evidence(slot):
    return tuple((AP.partition(":")[2], "FixtureAP", (3,NOW-delay)) for delay in (180,1320)) if slot==WLC else ()


def exercise(page, token, *, desktop):
    page.set_default_timeout(5500)
    page.set_viewport_size({"width":390,"height":820})
    seen=[]
    history=[]
    weekday_reads=[]
    asof_reads=[]
    def record(req):
        source=json.loads(req.post_data).get("source","") if (
            desktop and req.url.endswith("/api/desktop/analysis") and req.post_data) else req.url
        if "/api/observations/ap-as-of" in source:
            asof_reads.append(req)
        if WEEKDAY_ROUTE in source:
            weekday_reads.append(req)
        if ROUTE in source:
            seen.append(req)
        if urlsplit(source).path=="/api/history":
            history.append(parse_qs(urlsplit(source).query))
    page.on("request",record)
    page.locator("#global-wlc").select_option(WLC)
    open_secondary(page, "incidents")
    page.locator("[data-inc-tab=history]").click()
    expand_incident_tools(page)
    page.locator("#incidents-wlc-tools > summary").click()
    panel=page.locator("#operator-event-timeline")
    trigger=panel.get_by_role("button",name="최근 24시간 타임라인 보기")
    expect(trigger).to_be_enabled()
    assert not seen
    trigger.click()
    expect(panel).to_contain_text("펌웨어 변경")
    expect(panel).to_contain_text("상태 반복 전환")
    expect(panel).to_contain_text("KST")
    expect(panel).to_contain_text("기록 일부만")
    rank=panel.locator(".operator-warning-rank")
    expected_hour=((NOW-3)//3600+9)%24
    expect(rank.get_by_role("heading",name="시간대별 경고 순위")).to_be_visible()
    expect(rank).to_contain_text("관측 경고 3건")
    expect(rank).to_contain_text("실제 장애 건수는 아닙니다")
    expect(rank.locator("li")).to_have_count(1)
    expect(rank.locator("li")).to_contain_text(f"{expected_hour:02d}:00")
    assert rank.locator("meter").evaluate("m=>[m.value,m.max]")==[3,3]
    assert rank.evaluate("(e)=>e.getBoundingClientRect().width <= window.innerWidth")
    assert len(seen)==1
    expand=panel.locator("details.operator-event-group")
    expect(expand.locator("summary")).to_have_text("같은 AP 경고 2건 · 시각 펼치기")
    expect(expand.locator("li").first).not_to_be_visible()
    expand.locator("summary").click()
    expect(expand.locator("li").first).to_be_visible()
    expect(expand.locator("li")).to_have_count(2)
    assert len(set(expand.locator("li").all_text_contents()))==2
    assert len(seen)==1
    assert AP not in panel.inner_text()
    assert panel.evaluate("(e)=>e.getBoundingClientRect().width <= window.innerWidth")
    expand_incident_tools(page)
    page.locator("#incidents-wlc-tools > summary").click()
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    page.locator('table[data-column-schema="obs-ap"]').get_by_role("button",name="FixtureAP",exact=True).click()
    page.locator("#detailBody").get_by_role("button",name="장애 이력·조치",exact=True).click()
    expect(panel.get_by_role("button",name="최근 24시간 타임라인 보기")).to_be_enabled()
    assert len(seen)==1
    trigger.click()
    expect(panel).to_contain_text("FixtureAP")
    expect(panel).not_to_contain_text("펌웨어 변경")
    expect(rank).to_contain_text("관측 경고 2건")
    assert len(seen)==2
    assert ("?ap="+token) in ((seen[-1].post_data or "") if desktop else seen[-1].url)
    ap_group=panel.locator("details.operator-event-group")
    expect(ap_group.locator("li").first).not_to_be_visible()
    ap_group.locator("summary").focus()
    page.keyboard.press("Enter")
    expect(ap_group.locator("li").last).to_be_visible()
    assert len(seen)==2
    assert not weekday_reads
    ap_detail=page.locator("#detailBody")
    ap_detail.get_by_role("button",name="AP 요약으로 돌아가기").click()
    ap_detail.get_by_role("button",name="연결 단말·사용량",exact=True).click()
    weekdays=page.locator("#operator-ap-weekdays")
    weekdays.get_by_role("button",name="요일별 평균 단말 보기").click()
    expect(weekdays.locator("li")).to_have_count(7)
    expect(weekdays.locator("li").nth(0)).to_contain_text("0대")
    expect(weekdays.locator("li").nth(1)).to_contain_text("15대")
    expect(weekdays.locator("li").nth(2)).to_contain_text("미측정")
    expect(weekdays).to_contain_text("KST")
    assert len(weekday_reads)==1
    assert AP not in weekdays.inner_text()
    scope=page.evaluate("""async ({desktop,path,token,peer})=>{
      const q=path+"?id="+token;
      const valid={headers:{"X-AWQM-View":document.body.dataset.sessionView}};
      const read=p=>desktop?AwqmUnified.localResponse(p):fetch(p,valid);
      const foreign=await read(q+"&controller="+peer);
      const raw=await read(q+"&mac=aabbccddeeff");
      const scope=await read(q);
      const unauth=desktop?null:(await fetch(q)).status;
      return [foreign.status,raw.status,scope.headers.get("cache-control"),unauth];
    }""",{"desktop":desktop,"path":WEEKDAY_ROUTE,"token":token,"peer":PEER})
    assert scope==[404,400,"no-store",None if desktop else 403],scope
    ap_detail.get_by_role("button",name="AP 요약으로 돌아가기").click()
    ap_detail.get_by_role("button",name="장애 이력·조치",exact=True).click()
    machine=page.locator("#operator-ap-asof")
    assert not asof_reads
    machine.get_by_text("과거 AP 상태 보기",exact=True).click()
    instant=datetime.fromtimestamp(NOW-1800,timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M:%S")
    machine.get_by_label("과거 AP 기준 시각 KST").fill(instant)
    machine.get_by_role("button",name="이 시각 저장 관측 조회").click()
    expect(machine).to_contain_text("관측 1/1")
    expect(machine).to_contain_text("실제 AP Up/Down 미확인")
    expect(machine).to_contain_text("60%")
    assert AP not in machine.inner_text()
    assert len(asof_reads)==1
    proof=page.evaluate("""async ({desktop,token,peer,at})=>{
      const q="/api/observations/ap-as-of?id="+token+"&at="+at;
      const head={headers:{"X-AWQM-View":document.body.dataset.sessionView}};
      const read=p=>desktop?AwqmUnified.localResponse(p):fetch(p,head);
      const wrong=await read(q+"&controller="+peer);
      const actual=await read(q);
      const denied=desktop?null:(await fetch(q)).status;
      return [wrong.status,actual.status,actual.headers.get("cache-control"),denied];
    }""",{"desktop":desktop,"token":token,"peer":PEER,"at":NOW-1800})
    assert proof==[404,200,"no-store",None if desktop else 403],proof
    page.locator("#detailBody").get_by_role("button",name="대표 Radio 이력·추세 열기").click()
    drawer=page.locator("#detailBody")
    drawer.locator(".history-custom > summary").click()
    end=datetime.fromtimestamp(NOW+60,timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M")
    drawer.get_by_label("종료 시각 KST").fill(end)
    drawer.get_by_label("조회 기간").select_option("1")
    drawer.get_by_role("button",name="이력 조회",exact=True).click()
    expect(drawer.locator(".history-chart svg")).to_be_visible()
    assert len(seen)==2
    drawer.get_by_role("button",name="이벤트 점 표시").click()
    dots=drawer.locator(".operator-history-event-point")
    expect(dots.first).to_be_visible()
    assert len(seen)==3
    assert "?radio=" in ((seen[-1].post_data or "") if desktop else seen[-1].url)
    command_dot=drawer.locator('[class="operator-history-event-point"][aria-label*="명령 응답 지연"]')
    expect(command_dot).to_have_count(1)
    assert abs(float(command_dot.get_attribute("cx")) - (44+744*1740/3600)) < .01
    ap_dot=drawer.locator('[class="operator-history-event-point"][aria-label*="AP 상태 반복 전환"]').first
    ap_dot.click()
    expect(drawer.locator(".operator-history-event-detail")).to_contain_text("AP 상태 반복 전환")
    command_dot.focus()
    page.keyboard.press("Enter")
    inspect=drawer.locator(".operator-history-event-detail")
    expect(inspect).to_contain_text("WLC 참고")
    expect(inspect).to_contain_text("show cpuload")
    expect(inspect).to_contain_text("KST")
    expect(inspect).not_to_contain_text("펌웨어")
    assert AP not in inspect.inner_text()
    assert len(seen)==3
    focus=drawer.locator(".radio-history-focus")
    expect(focus.get_by_role("heading",name="이벤트 전후 30분")).to_be_visible()
    expect(focus.locator("svg")).to_be_visible()
    assert len(history)==3,history
    assert history[-1]=={"id":[history[0]["id"][0]],"start":[str(NOW-3600)],"end":[str(NOW)],
                         "resolution":["raw"],"controller":[WLC]},history[-1]
    page.keyboard.press("Escape")
    expect(panel).not_to_be_visible()


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        with Store(root/"observations",mode="diagnostic") as store:
            radio=Radio(AP+":0",AP,"FixtureAP",WLC,"5GHz",44,NOW,60,5,-90,
                        source="aos8-cli-unvalidated")
            store.save(radio)
            from dataclasses import replace
            store.save(replace(radio,observed_at=NOW-1801))
            view=DiagnosticView(store,lambda:NOW,selected_controllers=(WLC,PEER))
            view.publish({"coherent_controllers":1,"expected_controllers":1},[(radio.radio_id,NOW)],
                         ap_owner_site="lab",ap_owner_references=((AP.partition(":")[2],PEER,WLC,NOW-10),))
            ap_token=view.token("obs-ap\0"+AP)
            with server(root/"desktop") as (base,grant,devices),pw.chromium.launch() as browser:
                devices.profiles.configure_shared("fixture","fixture-only",False,[HOST])
                devices.monitor.command_timeline_source=command
                devices.monitor.ap_weekday_clients=lambda slot,mac,**_: weekday(mac) if slot==WLC else None
                devices.monitor.ap_intermittent_events=evidence
                with patch.object(devices.operations.diagnostics,"view",return_value=view), patch.object(
                    devices.profiles,"host_key_fingerprints",return_value={HOST:"synthetic-fixture"}):
                    page=browser.new_page()
                    page.goto(base+"#settings="+grant)
                    expect(page.locator("#nav")).to_be_visible()
                    exercise(page,ap_token,desktop=True)
                assert not devices.monitor.requests
            targets=[SimpleNamespace(id=WLC,ip=HOST),SimpleNamespace(id=PEER,ip="192.0.2.2")]
            with service_fixture(root/"service",view,service_targets=targets,
                                 workers={WLC:SimpleNamespace(ap_weekday_clients=weekday)},
                                 command_timeline=command,ap_intermittent_events=evidence) as (url,cert),pw.chromium.launch(
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)],
            ) as browser:
                page=browser.new_page()
                login(page,url,"operator")
                exercise(page,ap_token,desktop=False)
    print("Operator timeline PASS: explicit Desktop/HTTPS WLC and AP, narrow viewport and fixed fields")


if __name__=="__main__":
    main()
