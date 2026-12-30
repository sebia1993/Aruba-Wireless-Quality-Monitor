"""Exercise AP selection, stored interests and scoped actions on synthetic data."""
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from awqm.user_interests import UserInterests
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_routes import open_all_ap
from tools.ui3_routes import open_ap_mode, open_display_options, expand_ap_secondary


def verify(page, service):
    errors, downloads = [], []
    page.on("pageerror", lambda error: errors.append(type(error).__name__))
    page.on("download", lambda item: downloads.append(item.suggested_filename))
    page.set_default_timeout(7000)
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    open_all_ap(page)
    checks = page.locator("[data-ap-statistics-checkbox]")
    toolbar = page.locator("[data-ap-selection]")
    pin = toolbar.get_by_role("button", name="선택 AP 일괄 고정")
    reset = toolbar.get_by_role("button", name="선택 해제")
    expect(checks).to_have_count(25)
    expect(toolbar).to_be_hidden()
    for i in range(21):
        checks.nth(i).check()
    expect(pin).to_be_disabled()
    checks.nth(20).uncheck()
    expect(pin).to_be_enabled()
    reset.click()
    expect(toolbar).to_be_hidden()
    expect(checks.first).not_to_be_checked()
    for i in range(9):
        checks.nth(i).check()
    pin.click()
    accept = page.get_by_role("dialog", name="선택 AP 일괄 고정").get_by_role("button", name="고정", exact=True)
    if service:
        accept.click()
    else:
        # Keep the first write outstanding while the tab becomes visible.
        # An automatic list refresh used to detach the active toolbar mid-batch.
        held, writes = [], []
        endpoint = "**/api/desktop/analysis"

        def hold_first(route):
            data = route.request.post_data_json
            if data.get("source") == "/api/interests/add-ap":
                writes.append(data["fields"]["id"])
                if len(writes) == 1:
                    held.append(route)
                    return
            route.continue_()

        page.route(endpoint, hold_first)
        with page.expect_request(lambda req: req.url.endswith("/api/desktop/analysis") and
                                 req.post_data_json.get("source") == "/api/interests/add-ap"):
            accept.click()
        expect(toolbar).to_have_attribute("aria-busy", "true")
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator(".obs-hub-body")).not_to_have_attribute("aria-busy", "true")
        held.pop().continue_()
    # Nine serialized writes plus the authoritative read are one user action.
    expect(page.locator("#notice")).to_contain_text("새 고정 9대", timeout=15000)
    if not service:
        page.unroute(endpoint, hold_first)
        assert len(writes) == len(set(writes)) == 9
    expand_ap_secondary(page)
    page.locator("#ap-interest-menu > summary").click()
    more = page.locator("#operator-ap-pins [data-focus-key=ap-pin-expand]")
    pins = page.locator("#operator-ap-pins li")
    expect(pins).to_have_count(8)
    for count in (9, 8, 9):
        more.press("Enter")
        expect(pins).to_have_count(count)
    ninth = pins.nth(8)
    opener = ninth.locator("[data-focus-key^=operator-pin-open]")
    name = opener.inner_text()
    opener.click()
    expect(page.locator("#detailBody")).to_contain_text(name)
    page.keyboard.press("Escape")
    ninth.locator(".operator-ap-pin").click()
    expect(pins).to_have_count(8)
    row = page.locator('table[data-column-schema="obs-ap"] tbody tr').filter(has_text=name)
    row.locator(".operator-ap-pin").click()
    expect(pins).to_have_count(9)
    expand_ap_secondary(page)
    page.locator("#ap-interest-menu > summary").click()
    only = page.locator("#ap-pins-only")
    only.click()
    expect(checks).to_have_count(9)
    expect(only).to_have_attribute("aria-pressed", "true")
    # The status cards select a view; All AP clears the selected status.
    page.get_by_role("group", name="AP 상태별 조회").get_by_role("button", name=re.compile(r"^전체 AP")).click()
    expect(only).to_have_attribute("aria-pressed", "false")
    expect(checks).to_have_count(25)
    query = page.locator("#obs-hub-query")
    sort = page.locator("#obs-hub-radio-sort")
    query.fill("LAB-AP-0")
    expect(checks).to_have_count(9)
    sort.select_option("name")
    expect(page.locator(".obs-hub-body")).not_to_have_attribute("aria-busy","true")
    checks.first.check()
    open_display_options(page)
    page.locator("#v15-display-density").locator('[data-setting-value="roomy"]').click()
    page.locator("#display-return").press("Enter")
    expect(query).to_have_value("LAB-AP-0")
    expect(sort).to_have_value("name")
    expect(checks.first).to_be_checked()
    expect(toolbar).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-row-density","roomy")
    if service:
        held = []
        page.route("**/api/ui-session", lambda route: held.append(route), times=1)
        with page.expect_request("**/api/ui-session"):
            toolbar.get_by_role("button", name="선택 AP CSV 다운로드").click()
        query.fill("LAB-AP-11")
        expect(checks).to_have_count(1)
        expect(toolbar).to_be_hidden()
        with page.expect_response("**/api/ui-session"):
            held.pop().continue_()
        expect(checks.first).not_to_be_checked()
        checks.first.check()
        page.route("**/api/ui-session", lambda route: route.fulfill(status=401), times=1)
        toolbar.get_by_role("button", name="선택 AP CSV 다운로드").click()
        expect(checks).to_have_count(0)
    assert not downloads and not errors, (downloads, errors)


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time())
        store = Store(root / "records", mode="diagnostic")
        rows = []
        for idx in range(1, 26):
            ap = f"fixture:02:00:00:00:00:{idx:02x}"
            rows.append(Radio(ap+":0", ap, f"LAB-AP-{idx:02}", "WLC-1", "5GHz", 44, now,
                              20, 2, -96, idx, source="aos8-cli-unvalidated"))
        store.save_batch(rows)
        view = DiagnosticView(store, lambda: now)
        view.publish({}, [(row.radio_id, now) for row in rows])
        with server(root/"desktop") as (url, token, devices), pw.chromium.launch() as browser:
            devices.profiles.configure_shared("fixture","fixture-only",False,["192.0.2.1"])
            with patch.object(devices.operations.diagnostics, "view", return_value=view):
                page = browser.new_page()
                page.goto(url+"#settings="+token)
                verify(page, False)
                assert len(devices.operations.interests.list("desktop-user", view)["rows"]) == 9
                assert not devices.monitor.requests
        interests = UserInterests(root/"interests.db")
        with service_fixture(root/"service", view, interests=interests) as (url, cert), pw.chromium.launch(
                args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
            page = browser.new_page()
            login(page, url, "operator")
            verify(page, True)
            assert len(interests.list("fixture-operator", view)["rows"]) == 9
            assert not interests.list("fixture-admin", view)["rows"]
    print("AP interests, selection limits, settings return, CSV scope and expiry PASS")


if __name__ == "__main__":
    main()
