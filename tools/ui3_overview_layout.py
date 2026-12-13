"""Synthetic Chromium acceptance of the optional overview layout."""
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
    sections = regions.nth(2).locator(":scope > [data-overview-section]")
    def keys():
        return sections.evaluate_all("(nodes)=>nodes.map(n=>n.dataset.overviewSection)")
    def open_display():
        page.locator('#nav [data-view="settings"]').click()
        page.locator('[data-settings-tab="display"]').click()
        settings = page.locator("#operator-overview-layout-settings")
        expect(settings).to_be_visible()
        # Service settings defaults to device inventory and initiates its own overview request.
        requests.clear()
        return settings
    def overview():
        page.locator('#nav [data-view="overview"]').click()
        expect(regions).to_have_count(3)
        expect(regions.nth(2).get_by_role("heading",name="AP 최근 RF 관측")).to_be_visible()
        assert regions.evaluate_all("(rs)=>rs.map(r=>r.dataset.overviewRegion)") == ["summary","wlc","ap"]
    def no_deep_reads():
        reads=[r.url for r in requests if is_overview(r,compact=False) or path_of(r) in {"/api/history","/api/rf/hourly"}]
        assert not reads, reads
    expect(sections).to_have_count(3)
    assert keys()==["rf","history","radio"]
    no_deep_reads()
    form=open_display()
    form.get_by_role("checkbox",name="클러스터 RF·위험 관측 표시").uncheck()
    for _ in range(2):
        form.get_by_role("button",name="Radio 검증 상태 위로",exact=True).click()
    form.get_by_role("button",name="배치 저장").click()
    expect(form.get_by_role("status")).to_contain_text("저장했습니다")
    overview()
    expect(sections).to_have_count(2)
    assert keys()==["radio","history"]
    no_deep_reads()
    page.reload()
    overview()
    expect(sections).to_have_count(2)
    assert keys()==["radio","history"]
    with page.expect_response(lambda r:is_overview(r.request,compact=True)):
        page.get_by_role("button",name="새로 고침",exact=True).click()
    assert keys()==["radio","history"]
    no_deep_reads()
    form=open_display()
    form.get_by_role("button",name="기본 배치 복원").click()
    expect(form.get_by_role("status")).to_contain_text("기본 배치를 복원")
    overview()
    expect(sections).to_have_count(3)
    assert keys()==["rf","history","radio"]
    expect(regions.nth(2).locator(":scope > [data-overview-section][open]")).to_have_count(0)
    no_deep_reads()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = synthetic_view(root/"records")
        with server(root/"desktop") as (url, token, devices), pw.chromium.launch() as browser:
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page(viewport={"width":390,"height":840})
                requests=[]
                page.on("request",lambda req: requests.append(req))
                page.goto(url+"#settings="+token)
                exercise(page,requests)
                assert not devices.monitor.requests
                print(f"Chromium {browser.version}: Desktop 390px optional overview layout",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            page = browser.new_page(viewport={"width":1200,"height":850})
            requests=[]
            page.on("request",lambda req: requests.append(req))
            login(page,url,"operator")
            exercise(page,requests)
            print("Authenticated Service wide optional overview layout",flush=True)


if __name__ == "__main__":
    main()
