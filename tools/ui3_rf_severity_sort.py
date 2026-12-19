"""Verify AP and Radio reference ordering and scoped preference across reload."""
from tools.ui3_routes import open_ap_mode, expand_ap_filters
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def check(page):
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    ap = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    sort = page.locator("#obs-hub-radio-sort")
    expect(sort).to_have_value("severity")
    expect(ap.first).to_contain_text("DEMO-RF-2")
    sort.locator("xpath=ancestor::details").locator("summary").click()
    sort.select_option("utilization")
    expect(ap.first).to_contain_text("DEMO-RF-4")
    # Resetting a filter is not an instruction to discard the chosen sort.
    expand_ap_filters(page)
    page.locator('#obs-hub [data-radio-quick="attention"]').click()
    expand_ap_filters(page)
    page.locator('#obs-hub [data-radio-quick=""]').click()
    expect(sort).to_have_value("utilization")
    page.reload()
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    expect(sort).to_have_value("utilization")
    expect(ap.first).to_contain_text("DEMO-RF-4")
    open_ap_mode(page, "radios")
    radio = page.locator('table[data-column-schema="obs-radios"] tbody tr')
    expect(radio.first).to_contain_text("DEMO-RF-4")
    control = sort.locator("xpath=ancestor::details")
    if control.get_attribute("open") is None:
        control.locator("summary").click()
    sort.select_option("severity")
    expect(radio.first).to_contain_text("DEMO-RF-2")


if __name__=="__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as br:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":390,"height":760})
                page.goto(base+"#settings="+token)
                check(page)
            assert not devices.monitor.requests
            version=br.version
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as br:
                page=br.new_page()
                login(page,url,"operator")
                check(page)
        print("RF severity sort Desktop and authenticated Service Chromium PASS:",version)
