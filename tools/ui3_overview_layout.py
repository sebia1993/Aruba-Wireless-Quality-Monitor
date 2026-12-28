"""Synthetic Chromium acceptance of the fixed overview layout."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view
from tools.ui3_overview_history_lazy import path_of
from tools.ui3_routes import open_display_options


def is_overview(request, *, compact):
    url = urlsplit(request.url)
    if url.path == "/api/desktop/analysis" and request.method == "POST":
        body = request.post_data_json
        url = urlsplit(body.get("source", "") if isinstance(body, dict) else "")
    return (url.path == "/api/operations/overview"
            and (parse_qs(url.query).get("rf_summary") == ["omit"]) == compact)


def exercise(page, requests):
    page.set_default_timeout(7000)
    regions = page.locator("#content > [data-overview-region]")
    def stable_layout():
        expect(regions).to_have_count(3)
        assert regions.evaluate_all("(rs)=>rs.map(r=>r.dataset.overviewRegion)") == ["summary","wlc","history"]
        expect(regions.first.locator(".inventory-summary > [data-focus-key]")).to_have_count(4)
        status = page.locator("#overview-priority") if page.locator("body").get_attribute("data-host")=="desktop" else regions.first
        expect(status.locator(".status-cards > [data-focus-key]")).to_have_count(4)
        expect(regions.nth(1).locator(".wlc-coverage")).to_be_visible()
        expect(regions.nth(1).locator(".controller-card")).to_have_count(2)
        expect(regions.last.locator("#operator-overview-history > summary")).to_be_visible()
        expect(regions.last.locator("[role=tabpanel]")).to_have_count(0)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
        reads=[path_of(r) for r in requests if is_overview(r,compact=False) or
               path_of(r) in {"/api/history","/api/rf/hourly","/api/v15/hourly-rf","/api/v15/area-heatmap"}]
        assert not reads, reads

    # Layout order is fixed. Display changes, reload and the periodic refresh
    # must keep the KPI and WLC regions mounted above a collapsed history.
    stable_layout()
    for density in ("roomy","compact"):
        panel=open_display_options(page)
        panel.locator("#v15-display-density").locator(f'[data-setting-value="{density}"]').click()
        # Service device settings also read overview. Only measure this return.
        requests.clear()
        page.locator("#display-return").click()
        stable_layout()
        page.reload()
        expect(page.locator("html")).to_have_attribute("data-row-density",density)
        stable_layout()
        with page.expect_response(lambda r:is_overview(r.request,compact=True)):
            page.clock.fast_forward(15000)
        expect(page.locator("#content")).to_have_attribute("aria-busy","false")
        stable_layout()


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = synthetic_view(root/"records")
        with server(root/"desktop") as (url, token, devices), pw.chromium.launch() as browser:
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page(viewport={"width":390,"height":840})
                requests=[]
                page.on("request",lambda req: requests.append(req))
                page.clock.install()
                page.goto(url+"#settings="+token)
                exercise(page,requests)
                assert not devices.monitor.requests
                print(f"Chromium {browser.version}: Desktop 390px fixed overview layout",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            page = browser.new_page(viewport={"width":1200,"height":850})
            requests=[]
            page.on("request",lambda req: requests.append(req))
            page.clock.install()
            login(page,url,"operator")
            exercise(page,requests)
            print("Authenticated Service wide fixed overview layout",flush=True)


if __name__ == "__main__":
    main()
