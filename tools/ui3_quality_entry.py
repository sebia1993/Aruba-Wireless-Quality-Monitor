"""Q01: distinguish general entry, RF candidates, and confirmed service impact."""
from tools.ui3_routes import open_secondary
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_ap_area_health_cards import sample_view
from tools.ui3_incident_rf_filters import service_fixture


def scoped_response(res, path, required):
    parsed=urlparse(res.url)
    if parsed.path == "/api/desktop/analysis":
        parsed=urlparse(res.request.post_data_json.get("source") or "")
    params=parse_qs(parsed.query)
    return parsed.path == path and all(params.get(k)==[v] for k,v in required.items())


def exercise(page):
    page.set_default_timeout(7000)
    entry=page.locator("#nav [data-view=observations]")
    entry.click()
    expect(page.locator("#nav [data-view]")).to_have_text(["현황","AP 상태","설정"])
    expect(entry).to_have_attribute("aria-current","page")
    expect(page.locator('table[data-column-schema="obs-ap"] tbody')).to_contain_text("AP-3F-01")

    page.locator("#ap-secondary-tools > summary").click()
    page.locator("#ap-client-mode").click()
    expect(page.locator("#ap-client-mode")).to_have_text("AP 목록으로")
    entry.press("Enter")
    expect(page.locator('table[data-column-schema="obs-ap"] tbody')).to_contain_text("AP-3F-01")
    page.locator("#global-wlc").select_option("WLC-1")
    cards=page.get_by_role("group",name="AP 상태별 조회")
    suspected=cards.get_by_role("button",name="확인 필요 AP",exact=True)
    confirmed_card=page.locator("[data-ap-review-mode=confirmed]")
    expect(suspected).to_have_attribute("aria-pressed","true")
    expect(cards.get_by_role("button",name="전체 AP",exact=True).locator("[data-quality-count]")).to_contain_text("5대")
    expect(page.locator('table[data-column-schema="obs-ap"] tbody')).not_to_contain_text("AP-3F-03")
    # Reopen the existing RF candidate investigation deliberately. The
    # review card now represents the joined AP cohort, not raw RF counts.
    page.locator("#ap-secondary-tools > summary").click()
    page.locator("#nav [data-view=overview]").click()
    open_secondary(page, "incidents")
    page.locator("#incident-investigation-tools > summary").click()
    scope=page.locator("#inc-current-candidates")
    expect(scope).to_be_visible()
    expect(scope).to_contain_text("장애 판정 아님")
    expect(entry).to_have_attribute("aria-current","page")
    entry.click()
    expect(page.locator('table[data-column-schema="obs-ap"] tbody')).to_contain_text("AP-3F-01")
    hit={"id":"fixture-confirmed","physical":"fixture:02:00:00:00:00:01",
         "controller":"WLC-1","started":int(time())-100,"updated":int(time())-10,"impact":True,"state":"OPEN"}
    unconfirmed=dict(hit,id="fixture-reported",physical="fixture:02:00:00:00:00:02",
                     impact=False,suspected=True)
    outside=dict(hit,id="fixture-foreign",controller="WLC-2")
    duplicate=dict(hit,id="fixture-confirmed-second")
    with (patch("awqm.incident_workspace._v15",return_value=()),
          patch("awqm.incident_workspace._availability",return_value=()),
          patch("awqm.incident_workspace._rf",return_value=()),
          patch("awqm.incident_workspace._hang",return_value=[hit,unconfirmed,outside,duplicate])):
        page.locator(".obs-hub-top").get_by_role("button",name="새로고침",exact=True).click()
        expect(confirmed_card.locator("[data-quality-count]")).to_contain_text("1대")
        page.locator("#obs-radio-filter-details > summary").press("Enter")
        expect(confirmed_card).to_be_visible()
        with page.expect_response(lambda r:scoped_response(
                r,"/api/observations/aps",{"controller":"WLC-1","review":"confirmed"})) as confirmed:
            confirmed_card.click()
        result=confirmed.value.json()
        assert result["review_summary"]["confirmed"]==1 and result["total"]==1
        assert len(result["rows"])==1 and result["rows"][0]["review"]["confirmed"]
        expect(page.locator('table[data-column-schema="obs-ap"] tbody tr')).to_have_count(1)
        expect(page.locator('table[data-column-schema="obs-ap"] tbody')).to_contain_text("AP-3F-01")
        # Preserve the existing case index path and its independent total.
        page.locator("#ap-secondary-tools > summary").click()
        page.locator("#nav [data-view=overview]").click()
        open_secondary(page, "incidents")
        with page.expect_response(lambda r:scoped_response(
                r,"/api/incidents/cases",{"controller":"WLC-1","section":"current","impact":"confirmed"})) as case_reply:
            page.locator("#incident-index").get_by_role("button",name="서비스 영향 확인 사건만",exact=True).click()
        result=case_reply.value.json()
        assert result["targets"]==1 and result["total"]==2
        assert all(r["impact"] is True for r in result["rows"])
        expect(page.locator("#incident-index tbody tr")).to_have_count(2)
    expect(page.locator("#nav [data-view]")).to_have_count(3)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


if __name__ == "__main__":
    launch={"executable_path":os.environ.get("AWQM_TEST_CHROMIUM")}
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"fixture")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch(**launch) as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":1366,"height":850})
                page.goto(base+"#settings="+token)
                exercise(page)
            assert not devices.monitor.requests
            print("Q01 Desktop PASS",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)],**launch) as br:
            page=br.new_page(viewport={"width":390,"height":844})
            login(page,url,"operator")
            exercise(page)
            print("Q01 HTTPS Service operator PASS",flush=True)
        view.store.close()
