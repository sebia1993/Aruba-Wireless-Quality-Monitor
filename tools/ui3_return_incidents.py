"""Check return-from-away summaries against real scoped synthetic incident data."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from test_incidents_return_window import seed_return_window
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def exercise(page, current, requests):
    summary = page.locator("#operator-return-summary")
    expect(summary).to_be_hidden()
    page.evaluate("""() => {
        window.fixtureHidden=false;
        Object.defineProperty(document, "hidden", {get:()=>window.fixtureHidden, configurable:true});
        window.fixtureVisibility=value=>{
            window.fixtureHidden=value;
            document.dispatchEvent(new Event("visibilitychange"));
        };
    }""")
    page.clock.set_fixed_time(current)
    page.evaluate("window.fixtureVisibility(true)")
    page.clock.set_fixed_time(current + timedelta(seconds=9))
    page.evaluate("window.fixtureVisibility(false)")
    expect(summary.get_by_role("status")).to_contain_text("새 RF 위험 관측 3건")
    expect(page.locator("#heading")).to_have_text("종합 현황")
    timeline = summary.get_by_role("button", name="이 구간 위험 이력 보기")
    timeline.press("Enter")
    expect(page.locator("#heading")).to_have_text("장애 관리")
    host = page.locator("#incidents-history-host")
    expect(host.get_by_role("button", name="NEW-AT-START")).to_be_visible()
    expect(host.get_by_role("button", name="NEW-LATER")).to_be_visible()
    expect(host.get_by_role("button", name="OLD-ONGOING")).to_have_count(0)
    expect(host.get_by_role("button", name="AT-EXCLUSIVE-END")).to_have_count(0)
    host.get_by_role("button", name="복귀 구간 해제").click()
    expect(host.get_by_role("button", name="OLD-ONGOING")).to_be_visible()
    # A duplicate visible event does not re-fetch or re-announce the same return.
    page.evaluate("window.fixtureVisibility(false)")
    expect(summary).to_be_hidden()
    filtered = [q for q in requests if q.get("new_only") == ["1"]]
    checks = [q for q in filtered if q.get("size") == ["1"]]
    assert len(checks) == 1 and len(filtered) >= 2, filtered
    assert all(q["start"] == checks[0]["start"] and q["end"] == checks[0]["end"] for q in filtered)

    # Scope switches during the away period discard the old interval.
    page.clock.set_fixed_time(current)
    scope = page.locator("#wlc-quick-scope").get_by_role("button", name="WLC-1", exact=True)
    expect(scope).to_be_visible()
    page.evaluate("window.fixtureVisibility(true)")
    scope.click()
    expect(scope).to_have_attribute("aria-pressed", "true")
    page.clock.set_fixed_time(current + timedelta(seconds=9))
    page.evaluate("window.fixtureVisibility(false)")
    expect(summary).to_be_hidden()
    page.clock.set_fixed_time(current)
    page.evaluate("window.fixtureVisibility(true)")
    page.clock.set_fixed_time(current + timedelta(seconds=9))
    page.evaluate("window.fixtureVisibility(false)")
    expect(summary.get_by_role("status")).to_contain_text("새 RF 위험 관측 2건")
    expect(page.locator("#heading")).to_have_text("장애 관리")
    summary.get_by_role("button", name="닫기", exact=True).click()
    expect(summary).to_be_hidden()
    scoped_checks = [q for q in requests if q.get("new_only") == ["1"] and q.get("size") == ["1"]]
    assert len(scoped_checks) == 2 and scoped_checks[-1].get("controller") == ["WLC-1"], scoped_checks


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        current = datetime.now(timezone.utc).replace(microsecond=0)
        start = int(current.timestamp())
        store = Store(root / "records", mode="diagnostic")
        inc = seed_return_window(store, start)
        radios = []
        for i in (1, 2):
            ap = f"fixture:02:00:00:00:00:{i:02x}"
            radios.append(Radio(ap+":0", ap, f"TEST-AP-{i}", f"WLC-{i}", "5GHz",
                                44, start, 45, 2, -97, 7, source="aos8-cli-unvalidated"))
        store.save_batch(radios)
        view = DiagnosticView(store, lambda: start + 9, incidents=inc)
        view.publish({}, [(r.radio_id, start) for r in radios])
        with (
            server(root / "desktop") as (url, token, devices),
            patch.object(devices.operations.diagnostics, "view", return_value=view),
            pw.chromium.launch() as browser,
        ):
            page = browser.new_page(viewport={"width":390,"height":840})
            requests = []
            page.goto(url+"#settings="+token)
            page.evaluate("""() => {
                window.incidentFixtureQueries=[];
                const real=window.AwqmUnified.localResponse;
                window.AwqmUnified.localResponse=(path,...args)=>{
                    if(path.startsWith("/api/incidents?"))window.incidentFixtureQueries.push(path);
                    return real(path,...args);
                };
            }""")
            class LocalRequests:
                def __iter__(self):
                    return iter(parse_qs(urlsplit(path).query) for path in page.evaluate("window.incidentFixtureQueries"))
            exercise(page, current, LocalRequests())
            assert not devices.monitor.requests
            print(f"Chromium {browser.version}: Desktop 390px return summary")
        with service_fixture(root / "service", view) as (url, cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page = browser.new_page(viewport={"width":1200,"height":850})
                requests = []
                page.on("request", lambda req: requests.append(parse_qs(urlsplit(req.url).query)) if "/api/incidents?" in req.url else None)
                login(page,url,"operator")
                exercise(page, current, requests)
                print("Authenticated Service return summary")


if __name__ == "__main__":
    main()
