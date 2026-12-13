"""Synthetic Chromium acceptance of Overview's compact primary layout."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view, scoped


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
    expect(regions).to_have_count(3)
    assert regions.evaluate_all("(rs) => rs.map(r => r.dataset.overviewRegion)") == ["summary", "wlc", "ap"]
    assert page.locator("#content > :not([data-overview-region])").count() == 0
    expect(regions.first.get_by_text("서비스 모니터링 WLC 그룹")).to_be_visible()
    expect(regions.nth(1).get_by_role("heading", name="WLC 구성 현황")).to_be_visible()
    ap = regions.nth(2)
    expect(ap.get_by_role("heading", name="AP 최근 RF 관측")).to_be_visible()
    assert any(is_overview(r,compact=True) for r in requests)
    assert not any(is_overview(r,compact=False) for r in requests)
    optional = ap.locator("#overview-optional-details")
    with page.expect_response(lambda r:is_overview(r.request,compact=False)):
        optional.locator("summary").first.press("Enter")
    expect(optional).to_have_attribute("open","")
    expect(optional).to_contain_text("상세를 조회한 시점의 값입니다.")
    with page.expect_response(lambda r:is_overview(r.request,compact=True)):
        page.get_by_role("button",name="새로 고침",exact=True).click()
    expect(optional).to_have_attribute("open","")
    assert sum(is_overview(r,compact=False) for r in requests) == 1
    optional.locator("summary").first.press("Enter")
    expect(optional).not_to_have_attribute("open","")
    optional.locator("summary").first.press("Enter")
    expect(optional).to_contain_text("상세를 조회한 시점의 값입니다.")
    assert sum(is_overview(r,compact=False) for r in requests) == 1

    expect(ap.get_by_text("최근 RF 관측이며 장비 Up/Down을 뜻하지 않습니다.")).to_be_visible()
    target = ap.get_by_role("button", name="TEST-FIRST-AP", exact=True)
    expect(target).to_be_visible()
    expect(ap.get_by_role("button", name="TEST-SECOND-AP", exact=True)).to_be_visible()
    with page.expect_response(lambda r: scoped(r.request,"/api/observations/ap","WLC-1")):
        target.press("Enter")
    expect(page.locator("#detail")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#detail")).to_be_hidden()
    expect(target).to_be_focused()
    second = page.locator("#wlc-quick-scope").get_by_role("button",name="WLC-2",exact=True)
    second.click()
    expect(target).to_have_count(0)
    expect(ap.get_by_role("button",name="TEST-SECOND-AP",exact=True)).to_be_visible()
    expect(ap.locator("#overview-optional-details")).not_to_have_attribute("open","")
    with page.expect_request(lambda r: scoped(r,"/api/observations/aps","WLC-2")):
        ap.get_by_role("button",name="전체 AP 목록 보기",exact=True).click()
    expect(page.locator("#obs-tab-ap")).to_have_attribute("aria-selected","true")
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
                print(f"Chromium {browser.version}: Desktop 390px compact overview",flush=True)
        with service_fixture(root/"service",view) as (url,cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            page = browser.new_page(viewport={"width":1200,"height":850})
            requests=[]
            page.on("request",lambda req: requests.append(req))
            login(page,url,"operator")
            exercise(page,requests)
            print("Authenticated Service wide compact overview",flush=True)


if __name__ == "__main__":
    main()
