"""Check read-only kiosk startup/exit in local synthetic Desktop and Service."""
from pathlib import Path
from tools.ui3_routes import open_display_options
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def check(page, start):
    page.set_default_timeout(6500)
    page.goto(start)
    body=page.locator("body")
    expect(body).to_have_attribute("data-screen","noc")
    expect(body).to_have_attribute("data-kiosk","true")
    expect(page.locator(".operator-noc")).to_be_visible()
    expect(page.locator("#global-search")).to_be_hidden()
    expect(page.locator("#noc-detail-mode")).to_be_hidden()
    expect(page.get_by_role("button",name="키오스크 나가기",exact=True)).to_be_visible()
    assert page.evaluate("document.fullscreenElement===null")
    assert page.evaluate("parseFloat(getComputedStyle(document.querySelector('#heading')).fontSize)>=30")
    prev=urlsplit(page.url)
    page.keyboard.press("Escape")
    expect(body).to_have_attribute("data-screen","overview")
    expect(body).not_to_have_attribute("data-kiosk","true")
    after=urlsplit(page.url)
    assert parse_qs(after.query)=={"source":["fixture"]},after.query
    # Navigation rewrites only the safe screen bookmark. The desktop
    # launch grant, query parameters, path and origin must be untouched.
    assert (after.scheme,after.netloc,after.path)==(prev.scheme,prev.netloc,prev.path)
    def launch(fragment):
        return {k:v for k,v in parse_qs(fragment).items() if k not in {"bm","share","bookmark","v","view"}}
    assert launch(after.fragment)==launch(prev.fragment)
    page.reload()
    expect(body).to_have_attribute("data-screen","overview")
    page.locator("#nav [data-view=settings]").click()
    open_display_options(page)
    page.get_by_role("button",name="관제실 키오스크 열기",exact=True).click()
    expect(body).to_have_attribute("data-kiosk","true")
    assert page.evaluate("document.fullscreenElement===null")
    page.get_by_role("button",name="키오스크 나가기",exact=True).click()
    expect(body).to_have_attribute("data-screen","overview")
    invalid=start.replace("kiosk=1","kiosk=1&kiosk=0")
    page.goto(invalid)
    expect(body).not_to_have_attribute("data-kiosk","true")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=sample_view(root/"records")
        with server(root/"desktop") as (base,token,devices), pw.chromium.launch() as br:
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=br.new_page(viewport={"width":1366,"height":850})
                check(page,base.rstrip("/")+"/?kiosk=1&source=fixture#settings="+token)
            assert not devices.monitor.requests
            print("Desktop kiosk PASS",br.version,flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as br:
            page=br.new_page(viewport={"width":390,"height":850})
            page.goto(url.rstrip("/")+"/?kiosk=1&source=FIXTURE-NO-HOST-REFLECT")
            expect(page.locator("form[action='/auth/login']")).to_be_visible()
            expect(page.locator("[data-session-view]")).to_have_count(0)
            assert "FIXTURE-NO-HOST-REFLECT" not in page.content()
            login(page,url,"operator")
            check(page,url.rstrip("/")+"/?kiosk=1&source=fixture")
            print("Authenticated Service kiosk PASS",br.version,flush=True)


if __name__=="__main__":
    main()
