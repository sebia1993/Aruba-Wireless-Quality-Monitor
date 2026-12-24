"""Synthetic Chromium checks of protected AP batch pinning."""
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode
import csv
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_ap_large_list import ap_source
from tools.ui3_incident_rf_filters import sample_view, service_fixture


def verify(page):
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    rows = page.locator('table[data-column-schema="obs-ap"] tbody tr')
    first = rows.filter(has_text="DEMO-RF-1").locator(".operator-ap-pin")
    second = rows.filter(has_text="DEMO-RF-2").locator(".operator-ap-pin")
    expect(first).to_be_enabled(timeout=6000)
    first.click()
    expect(first).to_have_attribute("aria-pressed", "true")
    calls = []
    page.on("request", lambda req: calls.append(req) if req.method == "POST" else None)
    page.get_by_label("DEMO-RF-1 선택", exact=True).check()
    page.get_by_label("DEMO-RF-2 선택", exact=True).check()
    batch = page.get_by_role("button", name="선택 AP 일괄 고정", exact=True)
    expect(batch).to_be_enabled(timeout=5000)
    batch.click()
    dialog = page.get_by_role("dialog", name="선택 AP 일괄 고정")
    expect(dialog).to_be_visible()
    def startup_status_read(req):
        target = urlsplit(req.url)
        return (req.method == "POST" and target.path == "/api/desktop/devices"
                and not target.query and req.post_data_json == {"action": "startup_status"})

    cancel = dialog.get_by_role("button", name="취소", exact=True)
    if page.locator("body").get_attribute("data-host") == "desktop":
        # Deliberately observe the actual periodic status read during cancel.
        # It is a read-only action sent in an authenticated POST envelope;
        # any other POST still fails this no-mutation assertion.
        with page.expect_request(startup_status_read, timeout=5000):
            cancel.click()
        assert any(startup_status_read(req) for req in calls)
        assert not [req for req in calls if not startup_status_read(req)]
    else:
        cancel.click()
        assert not calls
    expect(first).to_have_attribute("aria-pressed", "true")
    expect(second).to_have_attribute("aria-pressed", "false")
    pending_lists = []

    def hold_new_scope(route):
        params = ap_source(route.request)
        if params and len(params.get("pins", [""])[0].split(",")) == 2:
            pending_lists.append(route)
        else:
            route.continue_()

    page.route("**/api/**", hold_new_scope)
    batch.click()
    dialog.get_by_role("button", name="고정", exact=True).click()
    expect(second).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#notice")).to_contain_text("새 고정 1대")
    expect(page.locator("#notice")).to_contain_text("이미 고정 1대")
    # The pin set changes AP order. Old checkboxes must stop advertising
    # selections immediately, even if fetching the new list is slow.
    for label in ("DEMO-RF-1", "DEMO-RF-2"):
        checkbox = page.get_by_label(label + " 선택", exact=True)
        expect(checkbox).to_be_disabled()
        expect(checkbox).not_to_be_checked()
    assert pending_lists
    for held in pending_lists:
        held.continue_()
    page.unroute("**/api/**", hold_new_scope)
    expect(page.locator(".obs-hub-body")).to_have_attribute("aria-busy", "false")

    def route(req):
        path = urlsplit(req.url).path
        return req.post_data_json.get("source", "") if path == "/api/desktop/analysis" else path

    writes = [req for req in calls if route(req) == "/api/interests/add-ap"]
    assert len(writes) == 1
    assert not [req for req in calls if route(req).startswith("/api/ap-detail-evidence")]
    export = page.get_by_role("button", name="선택 AP CSV 다운로드", exact=True)
    for label in ("DEMO-RF-1", "DEMO-RF-2"):
        page.get_by_label(""+label+" 선택", exact=True).check()
    expect(export).to_be_enabled(timeout=6000)
    with page.expect_download(timeout=5000) as pending:
        export.click()
    download = pending.value
    assert download.suggested_filename == "AWQM-selected-APs.csv"
    exported = list(csv.reader(io.StringIO(download.path().read_text(encoding="utf-8-sig"))))
    assert len(exported)==3 and {row[0] for row in exported[1:]}=={"DEMO-RF-1","DEMO-RF-2"}
    assert all(row[-1].endswith("+09:00") for row in exported[1:])
    assert not any("DEMO-RF-3" in row for row in exported)



if __name__ == "__main__":
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        view = sample_view(root/"records")
        with server(root/"desktop") as (base, token, devices), pw.chromium.launch() as browser:
            devices.dispatch(dict(action="configure", username="fixture", password="fixture-only",
                                  remember=False, hosts=["192.0.2.1"]))
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page()
                page.goto(base+"#settings="+token)
                verify(page)
                assert not devices.monitor.requests
        interests = UserInterests(root/"interests.db")
        with service_fixture(root/"service", view, interests=interests) as (url, cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list="+fixture_spki(cert)
        ]) as browser:
            page = browser.new_page()
            login(page, url, "operator")
            verify(page)
            assert len(interests.list("fixture-operator", view)["rows"]) == 2
            assert not interests.list("fixture-admin", view)["rows"]
    print("AP batch pin: Desktop and authenticated HTTPS Service PASS")
