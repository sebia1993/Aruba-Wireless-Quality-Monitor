"""Exact route and reload verification in disposable Desktop and HTTPS fixtures."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit
from playwright.sync_api import expect,sync_playwright
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def query(req):
    url=urlsplit(req.url)
    if url.path=="/api/desktop/analysis":
        url=urlsplit(req.post_data_json.get("source",""))
    return url


def business(req, enabled):
    url=query(req)
    return url.path=="/api/rf/hourly" and parse_qs(url.query).get("biz_hours")==(["1"] if enabled else None)


def exercise(page):
    page.set_default_timeout(6000)
    ctl=page.locator("#operator-overview-history > summary")
    box=page.locator("[data-hourly-choice]").get_by_label("업무시간만 (평일 08:00~17:00 KST)")
    with page.expect_response(lambda x:business(x.request,False)):
        ctl.click()
    expect(box).not_to_be_checked()
    with page.expect_response(lambda x:business(x.request,True)):
        box.click()
    expect(box).to_be_checked()
    outside=page.get_by_role("button",name="07시: 업무시간 집계 제외",exact=True)
    expect(outside).to_be_disabled()
    expect(outside).to_have_attribute("aria-label","07시: 업무시간 집계 제외")
    assert parse_qs(urlsplit(page.url).query)["biz_hours"]==["1"]
    page.reload()
    with page.expect_response(lambda x:business(x.request,True)):
        ctl.click()
    expect(box).to_be_checked()
    with page.expect_response(lambda x:business(x.request,False)):
        box.click()
    expect(box).not_to_be_checked()
    assert "biz_hours" not in parse_qs(urlsplit(page.url).query)


with TemporaryDirectory() as tmp,sync_playwright() as pw:
    root=Path(tmp)
    view=synthetic_view(root/"fixture")
    with server(root/"desktop") as (url,token,devices),pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser:
        with patch.object(devices.operations.diagnostics,"view",return_value=view):
            page=browser.new_page(viewport={"width":390,"height":840})
            page.goto(url+"#settings="+token)
            exercise(page)
            assert not devices.monitor.requests
    with service_fixture(root/"service",view) as (url,cert),pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM"),args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
        page=browser.new_page()
        login(page,url,"operator")
        exercise(page)
print("Desktop+HTTPS business hours: switch, actual filtered response, reload and clearing PASS")
