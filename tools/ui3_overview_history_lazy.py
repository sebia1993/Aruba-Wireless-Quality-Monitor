"""Real Chromium acceptance for explicit-only RF history in the overview."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view


def path_of(request):
    url = urlsplit(request.url)
    if url.path == "/api/desktop/analysis" and request.method == "POST":
        raw = request.post_data_json
        url = urlsplit(raw.get("source", "") if isinstance(raw, dict) else "")
    return url.path


def exercise(page, paths):
    page.set_default_timeout(6500)
    ctl = page.locator("#operator-overview-history > summary")
    panel = page.locator("#operator-overview-history")
    history = ("/api/rf/hourly", "/api/history")
    def reads():
        return [path for path in paths if path in history]
    expect(ctl).to_have_text("RF 이력·분포 보기")
    expect(panel.get_by_role("heading", name="RF 품질 추세")).to_have_count(0)
    assert reads() == [], reads()
    with page.expect_response(lambda r: path_of(r.request)=="/api/operations/overview"):
        page.get_by_role("button", name="새로 고침", exact=True).click()
    assert reads() == [], reads()
    with page.expect_response(lambda r: path_of(r.request)=="/api/history"):
        with page.expect_response(lambda r: path_of(r.request)=="/api/rf/hourly"):
            ctl.press("Enter")
    expect(panel.get_by_role("heading", name="RF 품질 추세")).to_be_visible()
    assert sorted(reads()) == sorted(history), reads()
    with page.expect_response(lambda r: path_of(r.request)=="/api/operations/overview"):
        page.get_by_role("button", name="새로 고침", exact=True).click()
    expect(panel.get_by_role("heading", name="RF 품질 추세")).to_be_visible()
    assert sorted(reads()) == sorted(history), reads()
    with page.expect_response(lambda r: path_of(r.request)=="/api/history"):
        panel.get_by_role("button", name="6시간", exact=True).click()
    expect(panel.get_by_role("button", name="6시간", exact=True)).to_have_attribute("aria-pressed", "true")
    with page.expect_response(lambda r: path_of(r.request)=="/api/operations/overview"):
        page.locator("#wlc-quick-scope").get_by_role("button",name="WLC-2",exact=True).click()
    expect(panel.get_by_role("heading", name="RF 품질 추세")).to_have_count(0)
    assert reads().count("/api/history") == 2 and reads().count("/api/rf/hourly") == 1, reads()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":390,"height":840})
                paths=[]
                page.on("request",lambda req:paths.append(path_of(req)))
                page.goto(url+"#settings="+token)
                exercise(page,paths)
                assert not devices.monitor.requests
                print(f"Chromium {browser.version}: Desktop 390px, explicit-only overview history")
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            page=browser.new_page(viewport={"width":1200,"height":850})
            paths=[]
            page.on("request",lambda req:paths.append(path_of(req)))
            login(page,url,"operator")
            exercise(page,paths)
            print("Authenticated Service, explicit-only overview history")


if __name__=="__main__":
    main()
