"""Synthetic MM scope must survive every AP status shortcut without exposing outside APs."""
from tools.ui3_routes import open_secondary
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import time
from unittest.mock import patch
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server
from tools.ui3_incident_rf_filters import sample_view
with TemporaryDirectory() as tmp, sync_playwright() as pw, server(Path(tmp)/"desktop") as (base, token, devices):
    root=Path(tmp)
    profiles=devices.profiles
    profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1","192.0.2.2","192.0.2.3"])
    outside,conductor,inside=profiles.list()
    profiles.set_device_role(conductor,"mm")
    now=int(time())
    assert profiles.record_management_roster(conductor,{"members":(inside.host,),"observed_at":now,"valid_until":now+60},Event())
    view=sample_view(root/"fixtures")
    with pw.chromium.launch(executable_path=os.environ["AWQM_TEST_CHROMIUM"]) as browser, patch.object(devices.operations.diagnostics,"view",return_value=view):
        page=browser.new_page(viewport={"width":390,"height":850})
        errors=[]
        page.on("pageerror",lambda error: errors.append(str(error)))
        page.goto(base+"#settings="+token)
        expect(page.locator("[data-focus-key=overview-quality]")).to_be_visible()
        nav=page.locator('#nav [data-view="observations"]')
        nav.click()
        scope="ma-"+conductor.id
        picker=page.locator("#global-cluster-scope")
        expect(picker.locator("option[value^='management:']")).to_have_count(1)
        picker.select_option("management:"+scope)
        expect(page.locator("#scope-summary")).to_contain_text(scope)
        cards=page.get_by_role("group",name="AP 상태별 조회")
        toolbar=page.get_by_role("group",name="AP 목록 도구줄")
        toolbar.get_by_role("button",name="관심 AP",exact=True).press("Enter")
        expect(toolbar.get_by_role("button",name="관심 AP",exact=True)).to_have_attribute("aria-pressed","true")
        cards.get_by_role("button",name="전체 AP",exact=False).press("Enter")
        expect(picker).to_have_value("management:"+scope)
        page.locator("#nav [data-view=overview]").click()
        open_secondary(page, "incidents")
        from tools.ui3_routes import expand_incident_tools
        expand_incident_tools(page)
        section=page.locator("#inc-current-candidates")
        expect(section).to_be_visible()
        expect(section).not_to_contain_text("DEMO-RF-")
        expect(page.locator("#scope-summary")).to_contain_text(scope)
        nav.click()
        expect(picker).to_have_value("management:"+scope)
        hit={"id":"fixture-confirmed-other-area","physical":"fixture:02:00:00:00:00:01","controller":outside.id,"started":now-60,"updated":now-5,"impact":True,"name":"WRONG-MM-AP","state":"OPEN"}
        with patch("awqm.incident_workspace._hang",return_value=[hit]):
            if not page.locator("#obs-radio-filter-details").evaluate("e=>e.open"):
                page.locator("#obs-radio-filter-details > summary").press("Enter")
            page.get_by_role("button",name="서비스 영향 확인 AP",exact=True).press("Enter")
            expect(page.get_by_role("button",name="서비스 영향 확인 AP",exact=True)).to_have_attribute("aria-pressed","true")
            page.locator("#nav [data-view=overview]").click()
            open_secondary(page, "incidents")
            page.locator("#incident-index").get_by_role("button",name="서비스 영향 확인 사건만",exact=True).click()
            index=page.locator("#incident-index")
            expect(index).to_contain_text("장애 AP · 서비스 영향 확인 기록")
            expect(index).to_contain_text("관련 기록 0건")
            expect(index).not_to_contain_text("WRONG-MM-AP")
        expect(page.locator("#scope-summary")).to_contain_text(scope)
        assert not devices.monitor.requests and not errors
print("Joint P01 + P04: four cards preserve selected MM scope, out-of-area suspect/confirmed evidence excluded, SSH=0")
