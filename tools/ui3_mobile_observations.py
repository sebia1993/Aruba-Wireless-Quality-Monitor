"""Verify the same observation rows become accessible cards at narrow widths."""
from tools.ui3_routes import open_all_ap, open_ap_mode
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view



def exercise(page):
    page.set_default_timeout(6500)
    page.locator('#nav [data-view="observations"]').click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    table = page.locator('table[data-column-schema="obs-ap"]')
    row = table.locator("tbody tr").first
    detail = row.locator("[data-physical-ap]")
    expect(detail).to_be_visible()
    identity = detail.get_attribute("data-physical-ap")
    assert row.evaluate("r=>getComputedStyle(r).display") == "grid", "no card layout"
    for w in (320, 390, 768):
        page.set_viewport_size({"width":w,"height":840})
        assert detail.get_attribute("data-physical-ap") == identity
        assert row.evaluate("""r=>r.clientWidth>0 && r.scrollWidth<=r.clientWidth+1 &&
          [...r.cells].filter(c=>!c.hidden).every(c=>
          c.querySelector(':scope > .obs-card-label[aria-hidden=true]')?.dataset.label)""")
    expect(table.get_by_role("row").first).to_be_attached()
    assert "columnheader" in table.aria_snapshot()
    assert not row.locator("td[hidden]").first.is_visible()
    assert table.evaluate("""t=>Array.from(t.tBodies[0].rows).every(r=>
        [...r.cells].every((c,i)=>c.querySelector('.obs-card-label').dataset.label===
            t.tHead.rows[0].cells[i].textContent.trim()))""")
    selection = row.locator("input[data-ap-statistics-checkbox]")
    if selection.count():
        selection.check()
        expect(selection).to_be_checked()
    detail.focus()
    detail.press("Enter")
    expect(page.locator("#detail")).to_be_visible()
    page.keyboard.press("Escape")
    expect(detail).to_be_focused()
    page.set_viewport_size({"width":1366,"height":840})
    assert row.evaluate("r=>getComputedStyle(r).display") == "table-row"
    expect(detail).to_be_focused()
    assert detail.get_attribute("data-physical-ap") == identity
    expect(row.locator(".obs-card-label").first).not_to_be_visible()
    page.set_viewport_size({"width":390,"height":840})
    open_ap_mode(page, "radios")
    radios = page.locator('table[data-column-schema="obs-radios"]')
    expect(radios.locator("tbody tr").first).to_be_visible()
    assert radios.locator("tbody tr").first.evaluate("r=>getComputedStyle(r).display") == "grid"
    sort = radios.get_by_role("button", name="채널 사용률", exact=False).first
    expect(sort).to_be_visible()
    sort.click()
    expect(radios.locator('th[aria-sort="descending"]').first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":390,"height":840},has_touch=True)
                page.goto(url+"#settings="+token)
                exercise(page)
            assert not devices.monitor.requests
            print("Desktop narrow observations PASS",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page=browser.new_page(viewport={"width":390,"height":840},has_touch=True)
            login(page,url,"operator")
            exercise(page)
            print("Authenticated Service narrow observations PASS",flush=True)


if __name__=="__main__":
    main()
