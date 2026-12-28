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


def exercise_service_coverage(page):
    """Only replace the service sample in the synthetic Desktop overview."""
    summary = page.locator('[data-overview-region="summary"]')
    expect(summary).to_be_visible()
    ap = summary.locator('[data-focus-key="kpi-ap"]')
    radio = summary.locator('[data-focus-key="kpi-radios"]')
    clients = summary.locator('[data-focus-key="kpi-client"]')
    path = "**/api/desktop/analysis"

    def sample(route):
        if not is_overview(route.request, compact=True):
            return route.continue_()
        response = route.fetch()
        data = response.json()
        observed = {"current": 2, "partial": 1}.get(status, 0)
        data["service_coverage"] = {
            "status": status, "expected": 2, "observed": observed,
            "last_observed_at": 1704067200 if observed else None,
            "next_due_at": 1704067260 if observed else None,
        }
        data["kpis"].update(aps=count, radios=count)
        data["client_count"] = {"mode": "unavailable", "reason": "awaiting_first_collection"}
        route.fulfill(response=response, json=data)

    page.route(path, sample)
    try:
        for status, count, label in (
            ("waiting", None, "첫 수집 대기"),
            ("current", 2, "2"),
            ("partial", 1, "1"),
            ("failed", None, "수집 실패"),
            ("delayed", None, "수집 지연"),
            ("current", 0, "0"),
            ("unavailable", None, "미측정"),
        ):
            with page.expect_response(lambda r: is_overview(r.request, compact=True)):
                page.clock.fast_forward(15000)
            for card in (ap, radio):
                expect(card.locator("strong")).to_have_text(label)
                if status == "partial":
                    expect(card).to_contain_text("부분 집계 1/2 WLC · 전체 합계 아님")
            if count is not None:
                expect(summary.locator('[data-focus-key="kpi-wlc"]')).to_contain_text(
                    "Radio 관측 1/2 WLC" if status == "partial" else "Radio 관측 2/2 WLC")
                expect(summary).to_contain_text("AP·Radio 최근 수집")
                expect(summary).to_contain_text("09:00:00 KST")
                expect(summary).to_contain_text("다음 수집 예정 2024-01-01 09:01:00 KST")
            else:
                expect(summary).not_to_contain_text("09:00:00 KST")
            expect(clients).to_contain_text("첫 단말 수집 대기")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
            assert summary.evaluate("""e => [...e.querySelectorAll('.ui-kpi,.panel-heading')]
                .every(card => card.scrollWidth <= card.clientWidth + 1 && card.scrollHeight <= card.clientHeight + 1)""")
    finally:
        page.unroute(path, sample)
    page.evaluate("awqmRefreshOverview()")


def exercise(page, requests):
    page.set_default_timeout(7000)
    regions = page.locator("#content > [data-overview-region]")
    expect(regions).to_have_count(3)
    assert regions.evaluate_all("(rs) => rs.map(r => r.dataset.overviewRegion)") == ["summary", "wlc", "history"]
    assert page.locator("#content > :not([data-overview-region])").count() == 0
    expect(regions.first.get_by_role("heading", name="관측 요약")).to_be_visible()
    expect(regions.nth(1).get_by_role("heading", name="WLC 구성 현황")).to_be_visible()
    expect(regions.nth(1).locator(".wlc-coverage")).to_be_visible()
    expect(page.locator(".operator-summary,#overview-optional-details")).to_have_count(0)
    history = regions.last.locator("#operator-overview-history")
    expect(history.locator(":scope > summary")).to_be_visible()
    assert any(is_overview(r,compact=True) for r in requests)
    assert not any(is_overview(r,compact=False) for r in requests)
    history.locator(":scope > summary").press("Enter")
    expect(history).to_have_attribute("open","")
    history.locator("#rf-tab-distribution").click()
    expect(history.get_by_role("heading", name="대역별 Radio 분포")).to_be_visible()
    assert not any(is_overview(r,compact=False) for r in requests)

    # AP rows live behind the AP KPI. Open the selected physical AP and
    # confirm the drawer returns keyboard focus to the same row.
    ap_kpi = regions.first.locator('[data-focus-key="kpi-ap"]')
    with page.expect_request(lambda r: scoped(r,"/api/observations/aps","")):
        ap_kpi.press("Enter")
    rows = page.locator('table[data-column-schema="obs-ap"]')
    target = rows.get_by_role("button", name="TEST-FIRST-AP", exact=True)
    expect(target).to_be_visible()
    expect(rows.get_by_role("button", name="TEST-SECOND-AP", exact=True)).to_be_visible()
    with page.expect_response(lambda r: scoped(r.request,"/api/observations/ap","")) as detail:
        target.press("Enter")
    data = detail.value.json()
    assert (data["controller"], data["ap_name"]) == ("WLC-1", "TEST-FIRST-AP")
    expect(page.locator("#detail")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#detail")).to_be_hidden()
    expect(target).to_be_focused()
    page.locator("#nav [data-view=overview]").click()
    second = page.locator("#global-wlc")
    with page.expect_response(lambda r: scoped(r.request,"/api/operations/overview","WLC-2")):
        second.select_option("WLC-2")
    expect(history).not_to_have_attribute("open","")
    with page.expect_request(lambda r: scoped(r,"/api/observations/aps","WLC-2")):
        ap_kpi.click()
    expect(page.locator("#ap-mode-ap")).to_have_attribute("aria-pressed","true")
    expect(target).to_have_count(0)
    expect(rows.get_by_role("button",name="TEST-SECOND-AP",exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    page.locator("#nav [data-view=overview]").click()
    status = page.locator("#overview-priority") if page.locator("body").get_attribute("data-host")=="desktop" else regions.first
    review=status.locator("[data-focus-key=overview-quality]")
    expect(review).to_contain_text("확인 필요 AP")
    expect(page.locator("[data-focus-key=overview-incidents]")).to_have_count(0)
    with page.expect_request(lambda r: scoped(r,"/api/observations/aps","WLC-2")):
        review.press("Enter")
    expect(page.locator('[data-ap-review-mode="review"]')).to_have_attribute("aria-pressed","true")
    expect(page.locator("#global-wlc")).to_have_value("WLC-2")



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
                exercise_service_coverage(page)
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
