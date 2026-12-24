"""AWQM-STAB-22 RF-1..4: actual authenticated product HTTP + rendered panel."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect
from awqm.diagnostic_view import DiagnosticView
from awqm.storage import Store
from awqm.v15_api import V15Services
from tools.ui3_incident_rf_filters import service_fixture
from tools.browser_validation import fixture_spki, login

DAY = int(datetime(2026, 12, 24, tzinfo=timezone(timedelta(hours=9))).timestamp())
NOW = DAY + 11 * 3600 + 30 * 60

def fixture_rows():
    rows = []
    for hour in (9, 10):
        for minute in (1, 2):
            for n in range(150):
                ap = f"fixture:02:00:00:00:{n//256:02x}:{n%256:02x}"
                rows.append(dict(site="fixture", physical_ap_id=ap, radio_id=ap+":0",
                    band="5GHz", observed_at=DAY+hour*3600+minute*60, owner_wlc_id="WLC-1",
                    utilization=80 if hour==10 and n<5 and minute==1 else 20,
                    interference=5, noise=-94, clients=10, frame_ts=DAY+hour*3600+minute*60))
    return rows

def exercise(page, *, blocked=False):
    opts = dict(dayStart=DAY, controller="WLC-1")
    if blocked:
        opts["observationScope"]={"service_scope":"standalone"}
    with page.expect_response(lambda r:urlsplit(r.url).path=="/api/v15/hourly-rf") as rr:
        page.evaluate("""opts => { document.querySelectorAll('#v15-hourly-rf-panel').forEach(p=>p.remove()); document.body.replaceChildren(AwqmV15Panels.hourlyRfPanel(opts)); }""", opts)
    response = rr.value
    assert response.ok, response.status
    payload=response.json()
    panel=page.locator("#v15-hourly-rf-panel")
    if blocked:
        expect(panel.locator("[role=status]")).not_to_contain_text("조회하는 중")
        return dict(api=payload,status=panel.locator("[role=status]").inner_text(),cells=panel.locator(".v15-hour-cell").count())
    expect(panel.locator(".v15-hour-cell")).to_have_count(24)
    out = {}
    for label,hour in (("RF-1",11),("RF-2",9),("RF-3",10)):
        cell=panel.locator(f'.v15-hour-cell[data-hour="{hour}"]')
        panel.get_by_label("표시 지표").select_option("ratio")
        ratio=cell.locator(".v15-hour-val").inner_text()
        cell.click()
        drill=panel.locator(".v15-hour-drill").inner_text()
        panel.get_by_label("표시 지표").select_option("count")
        count=cell.locator(".v15-hour-val").inner_text()
        out[label]=dict(api=payload["hours"][hour],ratio=ratio,count=count,drill=drill)
    return out

def assert_contract(out):
    unknown, zero, risk, held = [out[f"RF-{n}"] for n in range(1,5)]
    assert unknown["api"]["state"] == "in_progress" and unknown["api"]["zone"] is None
    assert unknown["ratio"] == unknown["count"] == "미측정", unknown
    for item, rounded, numerator in ((zero, "0%", 0),(risk,"3.3%",5)):
        api=item["api"]; peak=api["simultaneous_peak"]
        assert api["zone"]["N"] == api["zone"]["V"] == 150
        assert peak["status"] == "ok" and peak["risky_aps"] == numerator and peak["evaluable_aps"] == 150
        assert abs(peak["ratio_pct"]-100*numerator/150)<1e-9
        assert abs(api["cumulative_risk_ratio"]-100*numerator/150)<1e-9
        assert f"누적 위험률 {rounded}" in item["drill"], item
        assert f"동시 최대 위험 비율\t{rounded} (프레임 유효율 100%)" in item["drill"], item
    assert zero["ratio"] == "위험 0%" and zero["count"] == "위험 0대"
    assert not held["api"]["available"] and held["cells"] == 0 and "확인할 수 없습니다" in held["status"]

def main():
    p=argparse.ArgumentParser();p.add_argument("--output",type=Path,required=True)
    p.add_argument("--chromium",default=None)
    a=p.parse_args()
    with TemporaryDirectory() as tmp,sync_playwright() as pw:
        root=Path(tmp); store=Store(root/"data",mode="diagnostic")
        view=DiagnosticView(store,lambda:NOW,selected_controllers=("WLC-1",))
        svc=V15Services(root,store.root,clock=lambda:NOW)
        rows=fixture_rows()
        result=svc.hourly_rf.ingest_samples(rows,now=NOW,frame_expected_aps={"all":150,"wlc:WLC-1":150})
        svc.close()
        try:
            with service_fixture(root/"server",view) as (url,cert),pw.chromium.launch(
                    executable_path=a.chromium,args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page=browser.new_page(viewport={"width":1366,"height":900})
                login(page,url,"operator")
                out=exercise(page)
                out["RF-4"]=exercise(page,blocked=True)
                out["fixture"]={"samples":len(rows),"ingest":result,"now":NOW,"browser":browser.version}
        finally:
            store.close()
    a.output.parent.mkdir(parents=True,exist_ok=True)
    a.output.write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(out,ensure_ascii=False,indent=2))
    assert_contract(out)

if __name__=="__main__":
    main()
