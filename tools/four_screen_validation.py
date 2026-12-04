"""Check the four-screen incident workflow against the SQLite-backed desktop fixture."""
import csv
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect

from tools.browser_navigation import open_view


def check_incident_workbench(browser, url, output):
    context = browser.new_context(viewport={"width": 1366, "height": 768}, color_scheme="dark",
                                  accept_downloads=True)
    try:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(url)
        open_view(page, "observations")
        page.locator(".observation-results").get_by_role("button", name="DEMO-BROWSER-0102", exact=True).click()
        page.get_by_role("dialog").get_by_role("button", name="장애 분석 워크벤치 열기").click()
        rows = page.locator(".case-list [data-case]")
        detail = page.locator(".case-detail")
        expect(rows.first).to_have_attribute("aria-pressed", "true")
        expect(detail.locator(".case-timeline li").first).to_be_visible()
        expect(detail.get_by_role("region", name="관련 Radio 추세").locator("svg")).to_be_visible()
        expect(detail.locator(".case-metrics > div")).to_have_count(4)
        expect(page.locator("#detail")).to_be_hidden()
        page.screenshot(path=output / "workbench.png", animations="disabled")

        first = rows.first.get_attribute("data-case")
        last = rows.last.get_attribute("data-case")
        assert first != last, "SQLite fixture requires two distinct stored incidents"
        case_count = rows.count()
        delayed = []

        def detail_request(request, incident):
            if request.method != "POST" or not request.url.endswith("/api/desktop/analysis"):
                return False
            source = urlsplit(request.post_data_json["source"])
            return source.path == "/api/incident" and parse_qs(source.query).get("id") == [incident]

        def hold(route):
            if detail_request(route.request, first):
                delayed.append(route)
            else:
                route.continue_()

        page.route("**/api/desktop/analysis", hold)
        rows.first.click()
        expect(detail).to_have_text("이력 조회 중")
        with page.expect_response(lambda reply: detail_request(reply.request, last)) as response:
            rows.last.click()
        saved = response.value.json()
        assert saved["incident_id"] == last
        expect(detail.locator(".case-heading-block")).to_contain_text(last)
        assert len(delayed) == 1
        late = delayed[0]
        body = late.fetch()
        with page.expect_response(lambda reply: reply.request == late.request) as released:
            late.fulfill(response=body)
        assert released.value.json()["incident_id"] == first
        page.evaluate("new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
        expect(detail.locator(".case-heading-block")).to_contain_text(last)
        expect(rows.last).to_have_attribute("aria-pressed", "true")
        page.unroute("**/api/desktop/analysis", hold)

        event = detail.locator(".case-timeline button").first
        event.click()
        expect(event).to_have_attribute("aria-pressed", "true")
        revision = detail.get_by_label("근거 버전").input_value()
        assert event.inner_text() == "근거 #" + revision
        selected = next(item["evidence"] for item in saved["timeline"] if item["revision"] == int(revision))
        actual = detail.locator(".case-metrics strong").all_inner_texts()
        for value, (key, suffix) in zip(actual, (("utilization", "%"), ("interference", "%"),
                                                 ("noise", " dBm"), ("quality_score", " / 100"))):
            expected = selected.get(key)
            assert value == ("미측정" if expected is None else f"{expected:g}{suffix}"), key
        detail.get_by_role("button", name="원인 후보 / 근거", exact=True).click()
        cause = detail.get_by_role("region", name="원인 후보 / 근거")
        expect(cause).to_contain_text("관측 사실")
        expect(cause).to_contain_text("근거 #" + revision)
        expect(cause).to_contain_text("반대 근거 · 판단 제한")
        detail.get_by_role("button", name="CLI 원문", exact=True).click()
        cli = detail.get_by_role("region", name="CLI 원문")
        expect(cli.get_by_text("근거 시점의 CLI 원문", exact=True)).to_be_visible()
        expect(cli.get_by_role("button", name="이 시점의 원문 열기")).to_have_count(0)

        detail.get_by_role("button", name="분석 요약 복사", exact=True).click()
        summary = detail.locator("textarea")
        expect(summary).to_be_visible()
        assert rows.last.locator("strong").inner_text() in summary.input_value()
        with page.expect_download() as downloaded:
            detail.get_by_role("button", name="CSV 보고서", exact=True).click()
        download = downloaded.value
        assert download.suggested_filename == "awqm-incident-report.csv" and download.failure() is None
        with download.path().open(encoding="utf-8-sig", newline="") as stream:
            records = list(csv.DictReader(stream))
        assert records and all(row["incident_id"] == last for row in records)

        open_view(page, "history")
        # The fixture clock is pinned when its SQLite rows are created.
        cutoff = datetime.now(timezone(timedelta(hours=9))) - timedelta(minutes=10)
        page.get_by_label("조회 기준 시각 KST").fill(cutoff.strftime("%Y-%m-%dT%H:%M:%S"))
        page.get_by_role("button", name="과거 시점 조회", exact=True).click()
        expect(page.locator("#content")).to_contain_text("까지 기록된 장애 상태")
        open_view(page, "workbench")
        expect(detail.locator(".case-timeline li").first).to_be_visible()
        page.locator("#global-wlc").fill("MISSING")
        page.locator("#apply-scope").click()
        expect(rows).to_have_count(0)
        expect(detail).to_contain_text("선택할 수 있는 관측이 없습니다.")
        assert not errors, errors
        return {"cases": case_count, "stale_response_discarded": True,
                "selected_revision": int(revision), "csv_records": len(records),
                "history_cutoff": "pass", "empty_scope": "pass"}
    finally:
        context.close()


def check_observation_scope_change(browser, url, devices):
    diagnostics = devices.operations.diagnostics
    # The caller supplies the SQLite-backed view for the first account. The new
    # account starts with this disposable desktop's own empty publication.
    empty_view = type(diagnostics).view(diagnostics)
    devices.profiles.configure_shared("scope-old", "fixture-password", False, ["192.0.2.21"])
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(url)
        open_view(page, "observations")
        results = page.locator(".observation-results")
        first = results.get_by_role("button", name="DEMO-BROWSER-0001", exact=True)
        first.click()
        drawer = page.locator("dialog.observation-drawer")
        expect(drawer).to_be_visible()
        pending = []
        holding = True

        def radios(request):
            if request.method != "POST" or not request.url.endswith("/api/desktop/analysis"):
                return False
            return urlsplit(request.post_data_json["source"]).path == "/api/radios"

        def hold_radio(route):
            if holding and radios(route.request):
                pending.append(route)
            else:
                route.continue_()

        page.route("**/api/desktop/analysis", hold_radio)
        with patch.object(diagnostics, "view", return_value=empty_view):
            devices.profiles.configure_shared("scope-new", "fixture-password", False, ["192.0.2.22"])
            # Keep all newer Radio requests outstanding to prove the previous
            # scope is cleared immediately, even before a replacement arrives.
            expect(drawer).to_have_count(0, timeout=10000)
            expect(first).to_have_count(0)
            expect(results).to_have_attribute("aria-busy", "true")
            assert pending, "scope change did not start a new Radio snapshot"
            holding = False
            for route in pending:
                route.continue_()
            page.unroute("**/api/desktop/analysis", hold_radio)
            expect(results).to_contain_text("이 범위에 저장된 Radio 관측이 없습니다.")
            page.locator('[data-observation-tab="commands"]').click()
            page.locator('[data-observation-tab="radio"]').click()
            expect(results).to_contain_text("이 범위에 저장된 Radio 관측이 없습니다.")

        # A later published view must reach the open Radio tab automatically.
        expect(first).to_be_visible(timeout=22000)
        return {"previous_rows_cleared": True, "previous_drawer_closed": True,
                "empty_scope_rendered": True, "automatic_publication_refresh": True}
    finally:
        context.close()
