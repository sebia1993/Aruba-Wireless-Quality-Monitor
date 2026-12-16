"""Synthetic Desktop/Service exercise of the common WLC presentation filter."""
from tools.ui3_routes import open_ap_mode
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_secondary


def synthetic_view(root):
    now = int(time())
    store = Store(root, mode="diagnostic")
    rows = []
    for i, name in enumerate(("TEST-FIRST-AP", "TEST-SECOND-AP"), 1):
        ap = f"fixture:02:00:00:00:00:{i:02x}"
        rows.append(Radio(ap+":0", ap, name, f"WLC-{i}", "5GHz", 44, now, 45, 2, -97, 10*i,
                          source="aos8-cli-unvalidated"))
    store.save_batch(rows)
    view = DiagnosticView(store, lambda: now)
    view.publish({}, [(r.radio_id, now) for r in rows])
    return view


def scoped(request, path, controller):
    url = urlsplit(request.url)
    if url.path == "/api/desktop/analysis" and request.method == "POST":
        body = request.post_data_json
        url = urlsplit(body.get("source", "") if isinstance(body, dict) else "")
    return url.path == path and parse_qs(url.query).get("controller", [""]) == [controller]


def check(page):
    page.set_default_timeout(7000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    scope = page.locator("#wlc-quick-scope")
    all_wlcs = scope.get_by_role("button", name="전체 WLC", exact=True)
    second = scope.get_by_role("button", name="WLC-2", exact=True)
    expect(all_wlcs).to_have_attribute("aria-pressed", "true")
    with page.expect_request(lambda r: scoped(r, "/api/operations/overview", "WLC-2")):
        second.focus()
        second.press("Enter")
    expect(second).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#scope-summary")).to_contain_text("선택 WLC WLC-2")
    expect(second).to_be_focused()
    page.locator("#nav [data-view=observations]").click()
    with page.expect_request(lambda r: scoped(r, "/api/observations/aps", "WLC-2")):
        open_ap_mode(page, "ap")
    rows = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("TEST-SECOND-AP")
    with page.expect_request(lambda r: scoped(r, "/api/observations/aps", "")):
        all_wlcs.click()
    expect(rows).to_have_count(2)
    expect(page.locator("#ap-mode-ap")).to_have_attribute("aria-pressed", "true")
    expect(all_wlcs).to_have_attribute("aria-pressed", "true")
    with page.expect_request(lambda r: scoped(r, "/api/observations/aps", "WLC-2")):
        second.click()
    expect(rows).to_have_count(1)
    open_secondary(page, "incidents")
    current = page.locator('[data-inc-tab="current"]')
    if current.get_attribute("aria-selected") != "true":
        with page.expect_request(lambda r: scoped(r, "/api/incidents", "WLC-2")):
            current.click()
    expect(second).to_have_attribute("aria-pressed", "true")
    with page.expect_request(lambda r: scoped(r, "/api/incidents", "")):
        all_wlcs.click()
    expect(current).to_have_attribute("aria-selected", "true")
    expect(all_wlcs).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#global-wlc")).to_have_value("")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    assert not errors, errors


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = synthetic_view(root/"records")
        with server(root/"desktop") as (base, token, devices), pw.chromium.launch() as browser:
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page(viewport={"width":390,"height":760})
                page.goto(base+"#settings="+token)
                check(page)
                print("Desktop WLC scope PASS", browser.version, flush=True)
                assert not devices.monitor.requests
        with service_fixture(root/"service", view) as (url, cert), pw.chromium.launch(
            args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]
        ) as browser:
            page = browser.new_page(viewport={"width":1200,"height":850})
            login(page,url,"operator")
            check(page)
            print("Authenticated Service WLC scope PASS", browser.version, flush=True)


if __name__ == "__main__":
    main()
