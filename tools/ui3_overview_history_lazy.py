"""Real Chromium acceptance for explicit-only RF history in the overview."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.ui3_routes import open_all_ap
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
    weekly = {"/api/rf/groups", "/api/rf/weekly-heatmap", "/api/rf/weekly-comparison", "/api/rf/recurrent-aps"}
    hourly = {"/api/rf/hourly", "/api/v15/hourly-rf", "/api/v15/area-heatmap"}
    def reads():
        return [path for path in paths if path in weekly | hourly | {"/api/history"}]
    expect(ctl).to_have_text("RF 이력·분포 보기")
    assert reads() == [], reads()
    with page.expect_response(lambda r: path_of(r.request)=="/api/rf/hourly"):
        ctl.press("Enter")
    expect(panel.get_by_role("tab")).to_have_count(3)
    expect(page.locator("#rf-tab-hourly")).to_have_attribute("aria-selected","true")
    expect(panel.locator("[data-hourly-choice]")).to_be_visible()
    assert reads().count("/api/rf/hourly")==1 and set(reads()) <= hourly, reads()
    initial = reads()
    # A scheduled board refresh must reuse the live deck and its hourly controls.
    with page.expect_response(lambda r: path_of(r.request)=="/api/operations/overview"):
        page.clock.fast_forward(21000)
    expect(panel.locator("[data-hourly-choice]")).to_be_visible()
    assert reads()==initial, reads()
    page.locator("#rf-tab-hourly").press("ArrowRight")
    expect(page.locator("#rf-tab-distribution")).to_be_focused()
    expect(panel.get_by_text("대역별 Radio 분포",exact=True)).to_be_visible()
    expect(panel.locator("table caption")).to_contain_text("동일 AP")
    assert reads()==initial, reads()
    with page.expect_response(lambda r: path_of(r.request)=="/api/rf/groups"):
        page.locator("#rf-tab-distribution").press("End")
    expect(page.locator("#rf-tab-weekly")).to_have_attribute("aria-selected","true")
    assert reads().count("/api/rf/groups")==1, reads()
    with page.expect_response(lambda r: path_of(r.request)=="/api/operations/overview"):
        page.locator("#wlc-quick-scope").get_by_role("button",name="WLC-2",exact=True).click()
    expect(panel.get_by_role("tab")).to_have_count(0)
    assert reads().count("/api/rf/hourly")==1 and "/api/history" not in reads(), reads()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    # RF trend moved to AP detail. Keep the real initial and six-hour history requests.
    page.locator("#nav [data-view=observations]").click()
    open_all_ap(page)
    page.locator("[data-physical-ap]").first.click()
    page.locator("#detailBody").get_by_text("더보기",exact=True).press("Enter")
    trend=page.locator("#detailBody .operator-mini-trend").first
    with page.expect_response(lambda r: path_of(r.request)=="/api/history"):
        trend.locator("summary").click()
    with page.expect_response(lambda r: path_of(r.request)=="/api/history"):
        trend.get_by_role("button",name="6시간",exact=True).click()
    expect(trend.get_by_role("button",name="6시간",exact=True)).to_have_attribute("aria-pressed","true")
    assert reads().count("/api/history")==2, reads()


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root=Path(tmp)
        view=synthetic_view(root/"records")
        with server(root/"desktop") as (url,token,devices), pw.chromium.launch() as browser:
            with patch.object(devices.operations.diagnostics,"view",return_value=view):
                page=browser.new_page(viewport={"width":390,"height":840})
                page.clock.install()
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
            page.clock.install()
            paths=[]
            page.on("request",lambda req:paths.append(path_of(req)))
            login(page,url,"operator")
            exercise(page,paths)
            print("Authenticated Service, explicit-only overview history")


if __name__=="__main__":
    main()
