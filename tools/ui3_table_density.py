"""Verify row spacing is independent of text size and isolated to the current browser identity."""
from tools.ui3_routes import open_all_ap, open_ap_mode, open_display_options
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def exercise(page, *, touch=False):
    page.set_default_timeout(6500)
    root = page.locator("html")
    nav = page.locator("#nav")
    cell = page.locator('table[data-column-schema="obs-ap"] tbody td').first
    settings = page.get_by_role("group", name="표 행 간격", exact=True)
    compact_choice = settings.get_by_role("button", name="촘촘하게")
    roomy_choice = settings.get_by_role("button", name="넉넉하게")
    def open_ap():
        nav.locator("[data-view=observations]").click()
        open_ap_mode(page, "ap")
        open_all_ap(page)
        expect(cell).to_be_visible()
    def open_density():
        nav.locator("[data-view=settings]").click()
        open_display_options(page)
        expect(settings).to_be_visible()
    def metrics():
        return cell.evaluate("""n=>[n.getBoundingClientRect().height,
            parseFloat(getComputedStyle(n).paddingTop),getComputedStyle(n).fontSize]""")

    open_ap()
    page.get_by_role("button",name="글자 크게").click()
    expect(root).to_have_attribute("data-font-scale","lg")
    open_density()
    expect(compact_choice).to_have_attribute("aria-pressed", "true")
    roomy_choice.click()
    open_ap()
    roomy = metrics()
    open_density()
    expect(roomy_choice).to_have_attribute("aria-pressed", "true")
    compact_choice.click()
    open_ap()
    expect(root).to_have_attribute("data-row-density","compact")
    compact = metrics()
    if touch:
        assert page.evaluate("matchMedia('(any-pointer: coarse)').matches")
        assert compact[0:2] == roomy[0:2], (compact,roomy)
    else:
        assert compact[0] < roomy[0] and compact[1] < roomy[1], (compact,roomy)
    assert compact[2] == roomy[2], (compact,roomy)
    page.reload()
    expect(root).to_have_attribute("data-row-density","compact")
    expect(root).to_have_attribute("data-font-scale","lg")
    open_density()
    expect(compact_choice).to_have_attribute("aria-pressed", "true")
    roomy_choice.click()
    open_ap()
    expect(root).to_have_attribute("data-row-density","roomy")
    assert metrics() == roomy
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = synthetic_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":1200,"height":840})
                page.goto(url+"#settings="+token)
                exercise(page)
                assert not devices.monitor.requests
                print(f"Desktop row density PASS: Chromium {browser.version}",flush=True)
                touch=browser.new_page(viewport={"width":390,"height":840},has_touch=True)
                touch.goto(url+"#settings="+token)
                exercise(touch,touch=True)
                assert not devices.monitor.requests
                print("Touch viewport kept the original hit spacing",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as browser:
            page=browser.new_page(viewport={"width":390,"height":840})
            login(page,url,"operator")
            exercise(page)
            print(f"Authenticated Service 390px row density PASS: Chromium {browser.version}",flush=True)


if __name__=="__main__":
    main()
