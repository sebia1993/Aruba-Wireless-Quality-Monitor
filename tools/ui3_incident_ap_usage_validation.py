"""Browser validation from the real RF incident list through the desktop API."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import time

from playwright.sync_api import expect, sync_playwright

from awqm.ap_detail_cycle import DetailCycle, Packet, PollPolicy
from awqm.ap_detail_evidence import AP, Sample
from awqm.ap_detail_host import LocalAPDetailHost, Target
from awqm.incidents import Incidents
from tools.desktop_http_fixture import server
from tools.ui3_incident_rf_filters import sample_view, service_fixture
from tools.browser_validation import fixture_spki, login
from tools.ui3_routes import open_secondary, expand_incident_tools


def verify(browser, devices, base, credential, viewport):
    page=browser.new_page(viewport=viewport)
    errors=[]
    page.on("pageerror",lambda error:errors.append(str(error)))
    page.goto(base+"/#settings="+credential)
    view=devices.operations.diagnostics.view()
    with view.lock:
        radio,physical=next(iter(view.ap_index.items()))
        anchor=view.page(ap_radio_token=radio)["rows"][0]
        radio_id=radio
        token=view.token("obs-ap\0"+physical)
    controller=anchor["controller"]
    name=anchor["ap_name"]
    incident_id="0"*30+("01" if viewport["width"]>1000 else "02")
    now=int(time.time())
    evidence=json.dumps({"observed_at":now,"utilization":94,"interference":5,"noise":-95,
                         "candidates":[],"complete":True})
    case=(incident_id,physical+":"+anchor["band"],"operator:test:"+incident_id,
          name,controller,anchor["band"],now-5,now,None,None,"DETECTED",1,evidence)
    with view.incidents.transaction(wait=5) as db:
        db.execute("INSERT INTO rf_incidents VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",case)
        db.execute("INSERT INTO rf_incident_events VALUES (?,?,?,?,?)",(incident_id,1,now,"DETECTED",evidence))

    clock=[now]
    calls=[]
    ap=AP("test-group",token)
    def collect(target,owner):
        assert (target,owner)==(ap,controller)
        calls.append(clock[0])
        row=Sample(ap,radio_id,"bssid-fixture","hidden-fixture-identity","ssid-session","counter-session",
                   clock[0],2**63+(clock[0]-now)*100_000,0,ap_byte_counters=True,ssid="Test SSID")
        return Packet(clock[0],(row,),None,(),False,frozenset(),(0,0))
    cycle=DetailCycle(PollPolicy(1,2,60,180,300,20,10,120),collect,lambda:clock[0],permitted=lambda a,c:(a,c)==(ap,controller))
    devices.ap_detail=LocalAPDetailHost(lambda t:Target(ap,controller,frozenset({radio_id})) if t==token else None,cycle)

    open_secondary(page,"incidents")
    current=page.locator("[data-inc-tab=current]")
    if current.get_attribute("aria-selected")!="true":
        current.click()
    expand_incident_tools(page)
    scope=page.locator("#inc-current-formal")
    ap_button=scope.get_by_role("button",name=name,exact=True).first
    panel=page.locator("#detailBody")
    expect(ap_button).to_be_visible(timeout=15000)
    ap_button.click()
    expect(panel.get_by_role("heading",name=name+" · 현재 AP 요약")).to_be_visible()
    expect(panel.get_by_text("AP 연결 단말 수",exact=True)).to_be_visible()
    launch=panel.get_by_role("button",name="단말별 사용량 보기")
    launch.click()
    start=panel.get_by_role("button",name="5분 관측 시작")
    expect(start).to_be_visible()
    assert not calls
    if viewport["width"]>1000:
        events=[]
        def transient_start(route):
            request=route.request
            source=(request.post_data_json or {}).get("source","")
            if source.partition("?")[0]=="/api/ap-client-usage/start":
                events.append(source)
                if len(events)==1:
                    route.fulfill(status=503,json={"error":"transient_fixture"})
                    return
            route.continue_()
        page.route("**/api/desktop/analysis",transient_start)
        start.click()
        expect(panel).to_contain_text("조회가 지연되고 있습니다")
        expect(start).to_be_enabled(timeout=15000)
        assert len(events)==1 and not calls
    start.click()
    expect(panel).to_contain_text("첫 표본 대기")
    assert not calls
    cycle.tick()
    clock[0]+=60
    cycle.tick()
    expect(panel).to_contain_text("6.000 MB",timeout=15000)
    expect(panel).to_contain_text("0.800 Mbps")
    expect(panel).to_contain_text("60초")
    expect(panel.get_by_role("option",name="Test SSID")).to_have_count(1)
    assert "hidden-fixture-identity" not in panel.inner_text()
    routine=page.evaluate("""async id => {
        const paths=["/api/observations/ap?id=", "/api/ap-detail-evidence?window=300&id="];
        return Promise.all(paths.map(async p=>(await AwqmUnified.localResponse(p+id)).text()));
    }""",token)
    assert all("hidden-fixture-identity" not in payload and "Test SSID" not in payload for payload in routine)
    assert "phase" in routine[1] and "before_detail" in routine[1]
    panel.get_by_role("button",name="관측 중지").click()
    expect(panel).to_contain_text("종료")
    expect(panel).to_contain_text("6.000 MB")
    panel.get_by_role("button",name="목록으로 돌아가기").click()
    expect(ap_button).to_be_focused()
    assert calls==[now,now+60] and not errors, errors
    page.close()
    with view.incidents.transaction(wait=5) as db:
        db.execute("DELETE FROM rf_incident_events WHERE incident_id=?",(incident_id,))
        db.execute("DELETE FROM rf_incidents WHERE incident_id=?",(incident_id,))
    assert not devices.operations.focus.active_index()  # temporary data cannot create a durable episode
    for file in devices.profiles.root.rglob("*"):
        if file.is_file() and file.suffix in {".db",".sqlite",".log"}:
            assert b"hidden-fixture-identity" not in file.read_bytes()
            assert b"Test SSID" not in file.read_bytes()
    return {"width":viewport["width"],"provider_calls":len(calls),"page_errors":len(errors)}


def verify_service_boundary(browser, url, view):
    page=browser.new_page()
    login(page,url,"operator")
    with view.lock:
        token=view.token("obs-ap\0"+next(iter(view.ap_index.values())))
    result=page.evaluate("""async id => {
      const url="/api/observations/ap?summary=1&id="+id;
      const summary=await request(url);
      const access=await hostFetch("/api/ap-client-usage?id="+id+"&view="+"a".repeat(32));
      return {summary, denied:access.status};
    }""",token)
    assert result["summary"]["summary"] is True
    assert result["summary"]["ssids"] == []
    assert "hidden-fixture-identity" not in repr(result)
    assert result["denied"] in {403,404}
    page.close()
    return {"service_private_route":result["denied"],"ssid_count":len(result["summary"]["ssids"])}


def main():
    with TemporaryDirectory() as tmp, server(Path(tmp)/"desktop") as (base,credential,devices):
        view=sample_view(Path(tmp)/"data")
        view.incidents=Incidents(view.store,clock=view.clock)
        devices.dispatch(dict(action="configure",username="fixture",password="fixture-only-password",
                              remember=False,hosts=["192.0.2.11"]))
        with sync_playwright() as pw, patch.object(devices.operations.diagnostics,"view",return_value=view):
            path=os.environ.get("AWQM_VALIDATION_CHROMIUM")
            browser=pw.chromium.launch(**({"executable_path":path} if path else {}))
            try:
                results=[verify(browser,devices,base,credential,{"width":width,"height":800})
                         for width in (1360,820)]
            finally:
                browser.close()
            with service_fixture(Path(tmp)/"service",view) as (url,cert):
                with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)],
                                        **({"executable_path":path} if path else {})) as service_browser:
                    results.append(verify_service_boundary(service_browser,url,view))
            print(json.dumps(results))


if __name__=="__main__":
    main()
