"""Q01: distinguish general entry, RF candidates, and confirmed service impact."""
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
    quality=page.get_by_role("navigation",name="품질 및 장애 화면")
    expect(quality.get_by_role("button")).to_have_text(["AP 목록","장애 관리"])
    expect(quality.get_by_role("button",name="AP 목록",exact=True)).to_have_attribute("aria-current","page")
    expect(page.locator('table[data-column-schema="obs-ap"] tbody')).to_contain_text("AP-3F-01")

    page.locator("#ap-secondary-tools > summary").click()
    page.locator("#ap-client-mode").click()
    expect(page.locator("#ap-client-mode")).to_have_text("AP 목록으로")
    entry.press("Enter")
    expect(page.locator('table[data-column-schema="obs-ap"] tbody')).to_contain_text("AP-3F-01")
    page.locator("#global-wlc").select_option("WLC-1")
    cards=page.get_by_role("group",name="AP 상태별 조회")
    suspected=cards.get_by_role("button",name="이상 의심 AP",exact=True)
    with page.expect_response(lambda r:scoped_response(
            r,"/api/operations/overview",{"controller":"WLC-1","candidate_page":"1"})) as candidate:
        suspected.click()
    assert candidate.value.ok
    scope=page.locator("#inc-current-candidates")
    expect(scope).to_be_visible()
    expect(scope).to_contain_text("장애 판정 아님")
    expect(page.get_by_role("tab",name="현재 장애")).to_be_focused()
    expect(quality.get_by_role("button",name="장애 관리")).to_have_attribute("aria-current","page")

    entry.click()
    expect(page.locator('table[data-column-schema="obs-ap"] tbody')).to_contain_text("AP-3F-01")
    hit={"id":"fixture-confirmed","physical":"fixture:02:00:00:00:00:01",
         "controller":"WLC-1","started":int(time())-100,"updated":int(time())-10,"impact":True,"state":"OPEN"}
    unconfirmed=dict(hit,id="fixture-reported",physical="fixture:02:00:00:00:00:02",
                     impact=False,suspected=True)
    outside=dict(hit,id="fixture-foreign",controller="WLC-2")
    with patch("awqm.incident_workspace._hang",return_value=[hit,unconfirmed,outside]):
        with page.expect_response(lambda r:scoped_response(
                r,"/api/incidents/cases",{"controller":"WLC-1","section":"current","impact":"confirmed"})) as confirmed:
            cards.get_by_role("button",name="장애 AP",exact=True).click()
        assert [(r["id"],r["impact"]) for r in confirmed.value.json()["rows"]]==[("fixture-confirmed",True)]
        expect(page.locator("#incident-index")).to_contain_text("장애 AP · 서비스 영향 확인 기록")
        expect(page.locator("#incident-index tbody tr")).to_have_count(1)
    expect(quality.get_by_role("button")).to_have_count(2)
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
