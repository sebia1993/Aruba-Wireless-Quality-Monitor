"""Real loopback transport for the explicitly invoked weekly RF query."""
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.rf_history import RawHistory
from awqm.rf_metrics import Sample
from awqm.rf_rollup import Rollups
from awqm.rf_store import RFStore
from awqm.storage import Store, day_start
from awqm.weekly_rf_comparison import compare_weekly_rf
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture

ROUTE="/api/rf/weekly-heatmap"
COMPARE="/api/rf/weekly-comparison"
REPEAT="/api/rf/recurrent-aps"
GROUP="11111111-1111-4111-8111-111111111111"
FOREIGN="22222222-2222-4222-8222-222222222222"
STAMP=day_start("20261211")+10*3600
NOW=day_start("20261213")+60
HOST="192.0.2.1"
PROOF="synthetic-device-proof"


def fixture(store):
    rf=RFStore(store)
    gens,_=rf.sync_registrations({"WLC-1":(HOST,PROOF),"WLC-2":("192.0.2.2","fixture-other")},now=STAMP-3600)
    with store._db(rf.path) as db:
        db.executemany("INSERT INTO rf_group_v1 VALUES(?,?,?)",[(GROUP,"Fixture RF",NOW),(FOREIGN,"Other group",NOW)])
        db.executemany("INSERT INTO rf_membership_v1 VALUES(?,?,?,?)",[
            (gens["WLC-1"],GROUP,STAMP-7*86400-3600,None),(gens["WLC-2"],FOREIGN,STAMP-3600,None)])
        ap="fixture:02:00:00:00:aa:01"
        rid=ap+":0"
        db.execute("INSERT INTO rf_radio_catalog_v1 VALUES(?,?,?,?,?,?,?)",
                   (GROUP,rid,ap,"Fixture recurrent AP",0,gens["WLC-1"],STAMP+4*3600+72))
        raw=RawHistory(db,initialize=False)
        raw.save([Sample(group=GROUP,radio=rid,controller=gens["WLC-1"],band="5GHz",channel=44,
                         epoch="fixture",key=str(at+t),metric="utilization",at=at+t,value=value)
                  for at,value in ((STAMP-7*86400,80),(STAMP,80),(STAMP+3600,20),(STAMP+4*3600,90)) for t in (12,72)],membership_at=lambda *_:GROUP)
        for at in (STAMP-7*86400,STAMP,STAMP+3600,STAMP+4*3600):
            Rollups(raw,initialize=False).build(group=GROUP,band="5GHz",bucket=at,step=3600,watermark=NOW)
        db.execute("INSERT INTO rf_rollup_summary_v1 VALUES(?,?,?,?,?,?)",
                   (GROUP,"5GHz",STAMP+3*3600,3600,1,b"unavailable-fixture"))
    return DiagnosticView(store,lambda:NOW,selected_controllers=("WLC-1",))


def validate(page, desktop):
    results=page.evaluate("""async ({route,desktop,group,foreign})=>{
      const headers={"X-AWQM-View":document.body.dataset.sessionView};
      async function read(query, h=headers) {
        const url=route+query;
        const r=desktop?await AwqmUnified.localResponse(url):await fetch(url,{headers:h});
        return {code:r.status, cache:r.headers.get("cache-control"), data:await r.json()};
      }
      const query="?group="+group+"&band=5GHz";
      return [await read(query), await read(query+"&biz_hours=1"), await read(query+"&biz_hours=0"),
        await read("?group="+foreign+"&band=5GHz"),await read(query+"&controller=WLC-2"),
        desktop?null:await read(query,{})];
    }""",dict(route=ROUTE,desktop=desktop,group=GROUP,foreign=FOREIGN))
    first,biz,invalid,foreign,scope,nomarker=results
    assert first["code"] == 200 and first["cache"] == "no-store",first
    grid=first["data"]
    assert grid["days"][4]["hours"][10]["congested_percent"] == 100,grid["coverage"]
    assert grid["days"][4]["hours"][11]["congested_percent"] == 0
    assert grid["days"][4]["hours"][12]["state"] == "unknown"
    assert grid["coverage"]["eligible_hours"] == 168
    assert biz["data"]["coverage"]["eligible_hours"] == 45
    assert (invalid["code"],foreign["code"],scope["code"]) == (400,404,400),results[2:]
    if not desktop:
        assert nomarker["code"] == 403,nomarker


def validate_comparison_route(page, desktop):
    results=page.evaluate("""async ({compare,desktop,group,foreign})=>{
      const headers={"X-AWQM-View":document.body.dataset.sessionView};
      async function read(group, suffix="", h=headers) {
        const url=compare+"?group="+group+"&band=5GHz"+suffix;
        const r=desktop?await AwqmUnified.localResponse(url):await fetch(url,{headers:h});
        return {code:r.status, cache:r.headers.get("cache-control"), data:await r.json()};
      }
      return [await read(group,"&biz_hours=1"),await read(foreign),
              await read(group,"&start=0"),desktop?null:await read(group,"",{})];
    }""",dict(compare=COMPARE,desktop=desktop,group=GROUP,foreign=FOREIGN))
    first,foreign,illegal,nomarker=results
    assert (first["code"],first["cache"])==(200,"no-store"),first
    assert first["data"]["status"]=="partial_coverage",first
    assert first["data"]["coverage"]["matched_hours"]==1,first
    assert first["data"]["change_percent"] is None,first
    assert (foreign["code"],illegal["code"])==(404,400),results
    if not desktop:
        assert nomarker["code"]==403


def validate_recurrent_route(page, desktop):
    result, forbidden=page.evaluate("""async ({route,desktop,group,foreign})=>{
      async function read(id) {
        const url=route+"?group="+id+"&band=5GHz&biz_hours=1";
        const r=desktop?await AwqmUnified.localResponse(url):
          await fetch(url,{headers:{"X-AWQM-View":document.body.dataset.sessionView}});
        return {code:r.status,cache:r.headers.get("cache-control"),data:await r.json()};
      }
      return [await read(group),await read(foreign)];
    }""",dict(route=REPEAT,desktop=desktop,group=GROUP,foreign=FOREIGN))
    assert (result["code"],result["cache"],forbidden["code"])==(200,"no-store",404),(result,forbidden)
    assert result["data"]["coverage"]["withheld_hours"]==1,result
    assert result["data"]["rows"][0]["congested_hours"]==2,result
    assert "02:00:00:00:aa:01" not in str(result),result


def assert_local_png(page, button, required_text):
    from struct import unpack

    page.evaluate("""() => {
      const original=CanvasRenderingContext2D.prototype.fillText;
      window.__pngLabels=[];
      window.__restoreFill=()=>{CanvasRenderingContext2D.prototype.fillText=original;};
      CanvasRenderingContext2D.prototype.fillText=function(label,...args){
        window.__pngLabels.push(String(label));
        return original.call(this,label,...args);
      };
    }""")
    try:
        with page.expect_download() as saved:
            button.click()
        png=saved.value.path().read_bytes()
        assert png[:8]==b"\x89PNG\r\n\x1a\n"
        width,height=unpack(">II",png[16:24])
        assert 700<=width<=1600 and 180<=height<=900
        labels=" | ".join(page.evaluate("window.__pngLabels"))
        for expected in required_text:
            assert expected in labels,(expected,labels[:1000])
    finally:
        page.evaluate("window.__restoreFill()")


def assert_weekly_copy(page, compared, *fragments):
    # Stub clipboard transport only, not the real summary or UI action.
    page.evaluate("""() => {
      window.__weeklyCopied=null;
      Object.defineProperty(navigator,"clipboard",{configurable:true,value:{
        writeText(value){window.__weeklyCopied=value;return Promise.resolve();}
      }});
    }""")
    button=compared.get_by_role("button",name="주간 핵심 5줄 복사")
    expect(button).to_be_visible()
    button.click()
    expect(button).to_have_text("복사됨 ✓")
    summary=page.evaluate("window.__weeklyCopied")
    assert summary and len(summary.splitlines())==5,summary
    assert "KST" in summary and "서비스 장애 시간 아님" in summary
    for marker in fragments:
        assert marker in summary,(marker,summary)
    assert "192.0.2." not in summary and "https://" not in summary and "Fixture recurrent AP" not in summary,summary
    return summary


def validate_panel(page, view):
    page.set_default_timeout(7000)
    page.set_viewport_size({"width":390,"height":820})
    with patch.object(view,"weekly_rf",wraps=view.weekly_rf) as queried:
        page.locator('#nav [data-view="overview"]').click()
        page.locator("#operator-overview-history > summary").click()
        page.locator("#rf-tab-weekly").click()
        picker=page.locator('[data-rf-picker-group="'+GROUP+'"]')
        if picker.count() or not page.locator("#rf-filter-group").count():
            picker.get_by_role("button",name="이 클러스터 분석 열기").click()
        panel=page.locator("#rf-weekly-heatmap")
        button=panel.get_by_role("button",name="7일 혼잡 히트맵 보기")
        expect(button).to_be_enabled()
        queried.assert_not_called()
        button.click()
        expect(panel.locator('tbody td')).to_have_count(168)
        friday=panel.locator('tbody tr').nth(4).locator("td")
        expect(friday.nth(10)).to_have_text("100%")
        expect(friday.nth(11)).to_have_text("0%")
        expect(friday.nth(12)).to_have_text("미측정")
        expect(friday.nth(13)).to_have_text("보류")
        scroll=panel.get_by_role("region",name="요일과 시간별 RF 혼잡 히트맵")
        assert scroll.get_attribute("tabindex")=="0"
        assert scroll.evaluate("el=>el.scrollWidth > el.clientWidth && el.clientWidth <= window.innerWidth")
        expect(friday.nth(10)).to_have_attribute("aria-label",re.compile(r".*KST.*혼잡 60 / 관측 60 Radio·초"))
        assert queried.call_count==1
        png=panel.get_by_role("button",name="히트맵 PNG 저장")
        expect(png).to_be_visible()
        assert_local_png(page,png,("KST","100%","0%","미측정","보류"))
        assert queried.call_count==1
        panel.get_by_label("평일 업무시간만").check()
        expect(panel.locator("table")).to_have_count(0)
        assert queried.call_count==1
        button.click()
        expect(friday.nth(7)).to_have_text("제외")
        expect(friday.nth(8)).to_have_text("미측정")
        expect(friday.nth(17)).to_have_text("제외")
        expect(friday.nth(10)).to_have_text("100%")
        assert queried.call_count==2
        page.locator("#rf-filter-band").select_option("2.4GHz")
        expect(panel.locator("table")).to_have_count(0)
        assert queried.call_count==2
        button.click()
        expect(panel).to_contain_text("0/45시간 관측")
        assert queried.call_count==3
        assert queried.call_args.kwargs["band"]=="2.4GHz"
        page.locator("#rf-filter-band").select_option("5GHz")
        compare=panel.get_by_role("button",name="이번 주·지난주 비교")
        expect(panel.locator("#rf-week-comparison")).to_have_count(0)
        assert queried.call_count==3
        compare.click()
        compared=panel.locator("#rf-week-comparison")
        expect(compared).to_contain_text("1/45시간")
        expect(compared).to_contain_text("전체 증감률은 표시하지 않습니다")
        expect(compared).to_contain_text("KST")
        assert queried.call_count==4
        assert queried.call_args.kwargs["comparison"] is True
        partial=assert_weekly_copy(page,compared,"평일 08:00~17:00 KST","1/45시간","증감률 보류")
        assert "-50%" not in partial
        assert queried.call_count==4
        old_copy=compared.get_by_role("button",name="주간 핵심 5줄 복사").element_handle()
        page.locator("#rf-filter-band").select_option("2.4GHz")
        expect(compared).to_have_count(0)
        page.evaluate("window.__weeklyCopied=null")
        old_copy.evaluate("button=>button.click()")
        assert page.evaluate("window.__weeklyCopied") is None
        assert queried.call_count==4
        panel.get_by_label("평일 업무시간만").uncheck()
        monday=day_start("20261214")
        prev=monday-7*86400
        for old,status,text in ((120,"compared","혼잡 시간 증감 -50%"),(0,"zero_baseline","지난주 기준이 0")):
            calculated=compare_weekly_rf(monday+3600,[(monday,600,60)],[(prev,600,old)])
            assert calculated["status"]==status
            with patch.object(view,"weekly_rf",return_value={**calculated,"threshold":75}):
                compare.click()
                expect(compared).to_contain_text(text)
                if status=="zero_baseline":
                    expect(compared).not_to_contain_text("혼잡 시간 증감")
                    assert_weekly_copy(page,compared,"증감률 보류","지난주 기준이 0")
                else:
                    assert_weekly_copy(page,compared,"-50%","60 Radio·초","120 Radio·초")
        page.locator("#rf-filter-band").select_option("5GHz")
        recurrent=panel.get_by_role("button",name="반복 혼잡 AP Top 5")
        expect(panel.locator("#rf-recurrent-aps")).to_have_count(0)
        assert queried.call_count==4
        recurrent.click()
        ranking=panel.locator("#rf-recurrent-aps")
        expect(ranking).to_contain_text("Fixture recurrent AP")
        expect(ranking).to_contain_text("2시간대")
        expect(ranking).to_contain_text("120 Radio·초")
        expect(ranking).to_contain_text("일부 시간대")
        assert queried.call_count==5
        assert queried.call_args.kwargs["recurrent"] is True
        page.locator("#rf-filter-band").select_option("2.4GHz")
        expect(ranking).to_have_count(0)
        assert queried.call_count==5


def main():
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp)
        with Store(root/"records") as store:
            view=fixture(store)
            with server(root/"desktop") as (base,token,devices),pw.chromium.launch() as browser:
                devices.profiles.configure_shared("fixture","fixture-only",False,[HOST])
                with patch.object(devices.operations.diagnostics,"view",return_value=view), patch.object(
                    devices.profiles,"host_key_fingerprints",return_value={HOST:PROOF},
                ) as fingerprint:
                    page=browser.new_page()
                    page.goto(base+"#settings="+token)
                    page.wait_for_function("typeof AwqmUnified?.localResponse === 'function'")
                    validate(page,True)
                    validate_comparison_route(page,True)
                    validate_recurrent_route(page,True)
                    validate_panel(page,view)
                    fingerprint.return_value={HOST:"different-device-proof"}
                    unavailable=page.evaluate("q=>AwqmUnified.localResponse(q).then(r=>r.status)",ROUTE+"?group="+GROUP+"&band=5GHz")
                    assert unavailable == 404,unavailable
                assert not devices.monitor.requests
            targets=[SimpleNamespace(id="WLC-1",ip=HOST)]
            with service_fixture(root/"service",view,service_targets=targets) as (url,cert),pw.chromium.launch(
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)],
            ) as browser:
                page=browser.new_page()
                assert page.goto(url+ROUTE+"?group="+GROUP+"&band=5GHz").status==401
                login(page,url,"operator")
                validate(page,False)
                validate_comparison_route(page,False)
                validate_recurrent_route(page,False)
                validate_panel(page,view)
    print("Weekly RF PASS: explicit Desktop/HTTPS read, no-store, authorized cluster and Desktop device proof")


if __name__=="__main__":
    main()
