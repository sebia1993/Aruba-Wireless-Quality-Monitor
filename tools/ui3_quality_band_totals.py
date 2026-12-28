"""C01/D01: exact AP, band and SSID totals in the real Desktop UI."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from awqm.incidents import Incidents
from awqm.model import Radio
from awqm.observations_view import summarize_aps
from tools.ui3_routes import open_secondary
from tempfile import TemporaryDirectory
from unittest.mock import patch
from playwright.sync_api import expect, sync_playwright
from tools.browser_device_validation import server

sys.path.append(str(Path(__file__).resolve().parents[1]/"tests"))
from test_ap_client_count_evidence import QualityListFallbackRegression

def main():
    fixture=QualityListFallbackRegression()
    view,evidence=fixture.publication()
    assert evidence["total_clients"]==16
    try:
        with TemporaryDirectory() as root,sync_playwright() as p:
            with server(Path(root)) as (url,key,devices),p.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as b:
                devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
                from awqm.ap_client_usage import unique_ssid_counts
                physical=next(iter(view.ap_index.values()))
                ledger=Incidents(view.store, clock=lambda: 2002)
                view.incidents=ledger
                event_radio=Radio(physical+":0",physical,"DEMO-AP","WLC-1","5GHz",44,1999,91,5,-94)
                with ledger.transaction() as db:
                    case=ledger.observe(db,event_radio,"fixture",SimpleNamespace(status="DETECTED"),50)
                [ap]=summarize_aps(view,source="desktop",band="5GHz")["rows"]
                assert view.incident_detail(case)["comparison_ap"]==ap["id"]
                wired=":".join(physical.split(":")[-6:])
                inventory={"name":"DEMO-AP","ip":"192.0.2.20","mac":wired,"roles":"A"}
                entries=[("Staff","5GHz",44,10),("Staff","2.4GHz",6,3),
                         ("Guest","5GHz",44,2),("Guest","2.4GHz",6,1)]
                bsses=[];assoc={}
                for index,(label,band,channel,count) in enumerate(entries):
                    bssid=f"02:bb:00:11:22:{index+1:02x}"
                    bss={"ap_name":inventory["name"],"ssid":label,"bssid":bssid}
                    bsses.append(bss)
                    for n in range(count):
                        assoc[f"fixture-client-{index}-{n}"]=dict(bss)
                counts=unique_ssid_counts([inventory],[inventory],bsses,(assoc,{}),2002)
                assert counts[wired]["counts"]=={"Staff":13,"Guest":3}
                devices.monitor.states["WLC-1"]={"running":True,
                    "sources":[{"command":"show ap bss-table","status":"parsed","last_success_at":2002}],
                    "tables":{"SSID / BSSID": (("AP","SSID","BSSID","Band"),tuple(
                        (inventory["name"],label,bss["bssid"],band,str(channel),count,count,"fixture observed")
                        for bss,(label,band,channel,count) in zip(bsses,entries,strict=True)))}}
                with patch.object(devices.operations.diagnostics,"view",return_value=view), \
                     patch.object(devices.monitor,"ap_ssid_counts",return_value=counts,create=True):
                    page=b.new_page(viewport={"width":1366,"height":768})
                    page.clock.install(time=datetime.fromtimestamp(2002, tz=timezone.utc))
                    page.goto(url+"#settings="+key)
                    page.locator("#nav [data-view=observations]").click()
                    row=page.locator('table[data-column-schema="obs-ap"] tbody tr')
                    expect(row).to_have_count(1)
                    expect(row).to_contain_text("DEMO-AP")
                    expect(row).to_contain_text("16대")
                    expect(row).not_to_contain_text("Radio 합산")
                    expect(row.locator(".ap-total-method")).to_have_count(0)
                    page.locator("#obs-radio-filter-details > summary").click()
                    page.locator('[data-operator-band="5GHz"]').click()
                    for text in ("16대","5GHz 12대","ch44","91%","5%"):
                        expect(row).to_contain_text(text)
                    page.locator('[data-focus-key^="obs-ap-"]').first.click()
                    expect(page.locator(".ap-summary-total")).to_contain_text("16대")
                    method = ("2.4 GHz 4대 · 5 GHz 12대 · 같은 회차의 대역별 단말 수를 합산했습니다. "
                              "단말 목록과 대수가 일치합니다.")
                    expect(page.locator(".ap-summary-total .ap-total-method")).to_have_text(method)
                    detail=page.locator("#detailBody")
                    expect(detail.get_by_role("region",name="AP 요약",exact=True)).to_be_visible()
                    expect(detail.get_by_role("tab")).to_have_count(0)
                    detail.locator(".ap-ssid-details > summary").click()
                    summaries=detail.locator(".ap-ssid-group > summary")
                    expect(summaries).to_have_count(2)
                    for label,count in (("Staff",13),("Guest",3)):
                        row=summaries.filter(has_text=label)
                        expect(row).to_contain_text(f"고유 단말 {count}대")
                    rf=detail.locator("table").filter(has_text="Radio 근거 및 상세")
                    for band,channel,util,noise,clients in (("5GHz",44,91,5,12),("2.4GHz",6,24,2,4)):
                        row=rf.locator("tbody tr").filter(has_text=band)
                        for cell in (str(channel),f"{util}%",f"{noise}%",f"{clients}"):
                            expect(row).to_contain_text(cell)
                    staff=summaries.filter(has_text="Staff")
                    staff.click()
                    expect(staff.locator("xpath=..").locator("tbody tr")).to_have_count(2)
                    assert "fixture-client-" not in detail.inner_text()
                    page.locator("#close").click()
                    open_secondary(page,"incidents")
                    page.locator("#incident-investigation-tools > summary").click()
                    incident=page.locator("#inc-current-formal").get_by_role("button",name="DEMO-AP",exact=True)
                    incident.click(timeout=8000)
                    expect(detail.get_by_role("heading",name="DEMO-AP · 현재 AP 요약",exact=True)).to_be_visible()
                    expect(detail).to_contain_text("장애 발생 시점이 아닌 현재 수집 결과입니다.")
                    incident_total=detail.get_by_text("AP 연결 단말 수",exact=True).locator("xpath=..")
                    amount=incident_total.locator(":scope > span")
                    expect(amount).to_contain_text("16대")
                    expect(amount.locator(".ap-total-method")).to_have_text(method)
                    assert "fixture-client-" not in detail.inner_text()
                    page.close()
                assert not devices.monitor.requests
        print("C01: 16 overall, 5GHz 12, ch44/91%/5%, summary/incident 16, bands 12/4, SSID Staff13/Guest3, expandable BSSID; no extra SSH")
    finally:
        fixture.doCleanups()
if __name__=="__main__":
    main()
