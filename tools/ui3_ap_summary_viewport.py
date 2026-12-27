"""C01/D01: exact AP, band and SSID totals in the real Desktop UI."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs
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
                    def first_review(response):
                        request=response.request
                        if request.method!="POST" or urlsplit(request.url).path!="/api/desktop/analysis":
                            return False
                        source=urlsplit(request.post_data_json.get("source",""))
                        return source.path=="/api/observations/aps" and parse_qs(source.query).get("review")==["review"]
                    # Navigation, backend proof, and DOM commit are distinct
                    # stages. A cold Windows worker can take >5 seconds to
                    # deliver the first valid AP query. Keep the one-row
                    # assertion strict after observing its real response.
                    with page.expect_response(first_review,timeout=20000) as pending:
                        page.locator("#nav [data-view=observations]").click()
                    response=pending.value
                    assert response.status==200, f"C01 initial AP review HTTP {response.status}"
                    initial=response.json()
                    assert initial.get("available") is True and initial.get("total")==1 and len(initial.get("rows",[]))==1, (
                        f"C01 initial review proof: available={initial.get('available')}, total={initial.get('total')}, rows={len(initial.get('rows',[]))}")
                    body=page.locator("#obs-hub .obs-hub-body")
                    expect(body).to_have_attribute("aria-busy","false")
                    row=page.locator('table[data-column-schema="obs-ap"] tbody tr')
                    expect(row).to_have_count(1)
                    expect(row).to_contain_text("16대")
                    page.locator("#obs-radio-filter-details > summary").click()
                    page.locator('[data-operator-band="5GHz"]').click()
                    for text in ("16대","5GHz 12대","ch44","91%","5%"):
                        expect(row).to_contain_text(text)
                    page.locator('[data-focus-key^="obs-ap-"]').first.click()
                    total=page.locator(".ap-summary-total")
                    expect(total).to_contain_text("16대")
                    expect(total).to_be_in_viewport(ratio=1)
                    expect(page.locator(".ap-incident-summary h4")).to_be_in_viewport()
                    expect(page.locator(".ap-incident-summary").get_by_text("다음 확인:",exact=False)).to_be_in_viewport()
                    rf_heading=page.locator("#detailBody h4").filter(has_text="Radio · RF 관측")
                    rf_heading.scroll_into_view_if_needed()
                    expect(rf_heading).to_be_in_viewport()
                    assert page.locator(".ap-summary-radio .table-wrap").evaluate(
                        "box => box.scrollWidth <= box.clientWidth + 1"), "AP Radio evidence requires horizontal scrolling"
                    equipment=page.locator(".ap-summary-equipment")
                    expect(equipment).not_to_have_attribute("open", "")
                    expect(page.locator(".operator-ap-note-editor")).to_be_hidden()
                    if screenshot := os.environ.get("AWQM_AP_SUMMARY_SCREENSHOT"):
                        page.screenshot(path=screenshot)
                    ssid_heading=page.locator("#detailBody .ap-ssid-details > summary")
                    ssid_heading.press("Enter")
                    ssid_heading.scroll_into_view_if_needed()
                    expect(ssid_heading).to_be_in_viewport()
                    equipment.get_by_text("장비·메모", exact=True).press("Enter")
                    expect(page.locator(".operator-ap-note-editor")).to_be_visible()
                    equipment.get_by_text("장비·메모", exact=True).press("Enter")
                    # The primary evidence must precede equipment editing and inventory.
                    assert total.evaluate("""el => {
                        const pane=el.closest('#detailBody');
                        const editor=pane.querySelector('.operator-ap-note-editor');
                        const inventory=[...pane.querySelectorAll('h4')].find(n=>n.textContent.includes('인벤토리 및 물리 식별'));
                        return (!editor || !!(el.compareDocumentPosition(editor)&Node.DOCUMENT_POSITION_FOLLOWING))
                            && (!inventory || !!(el.compareDocumentPosition(inventory)&Node.DOCUMENT_POSITION_FOLLOWING));
                    }"""),"AP summary primary evidence follows equipment editing"
                    detail=page.locator("#detailBody")
                    expect(detail.get_by_role("region",name="AP 요약",exact=True)).to_be_visible()
                    expect(detail.get_by_role("tab")).to_have_count(0)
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
                    page.close()
                assert not devices.monitor.requests
        print("C01: 16 overall, 5GHz 12, ch44/91%/5%, summary 16, bands 12/4, SSID Staff13/Guest3, expandable BSSID; no extra SSH")
    finally:
        fixture.doCleanups()
if __name__=="__main__":
    main()
