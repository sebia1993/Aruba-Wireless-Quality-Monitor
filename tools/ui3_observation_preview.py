"""Check quick-observation previews in Chromium; never access a real device."""
from tools.ui3_routes import open_ap_equipment
from tools.ui3_routes import open_ap_mode
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.diagnostic_view import DiagnosticView
from awqm.model import Radio
from awqm.storage import Store
from tools.browser_device_validation import server
from tools.browser_validation import fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture


def check(page, *, touch=False):
    requests, errors = [], []
    page.set_default_timeout(5000)
    page.on("request", lambda request: requests.append(request.url) if "/api/" in request.url else None)
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.locator("#nav [data-view=observations]").click()
    open_ap_mode(page, "ap")
    name = page.locator("#obs-hub").get_by_role("button", name="SITE-AP-01", exact=True)
    expect(name).to_be_visible()
    name.click()
    open_ap_equipment(page)
    editor = page.locator(".operator-ap-note-editor")
    memo = editor.get_by_role("textbox")
    memo.fill("점검 <b>메모</b>")
    memo.press("Enter")
    expect(editor).to_contain_text("이 브라우저에 저장했어요.")
    page.locator("#close").click()
    page.locator("#obs-hub-query").focus()
    expect(page.locator("#detail")).to_be_hidden()
    card = page.locator("#obs-quick-preview")
    before = len(requests)
    if touch:
        page.get_by_role("button", name="SITE-AP-01 빠른 미리보기").tap()
    else:
        name.hover()
    expect(card).to_be_visible()
    expect(card).to_contain_text("점검 <b>메모</b>")
    expect(card.locator("b")).to_have_count(0)
    expect(card).to_contain_text("0대")
    if touch:
        expect(card).to_contain_text("합성 위치 A")
    else:
        expect(card).not_to_contain_text("합성 위치 A")
    expect(card).to_contain_text("기준선")
    expect(page.locator("#detail")).to_be_hidden()
    if touch:
        page.get_by_role("button", name="SITE-AP-01 빠른 미리보기").tap()
    else:
        name.focus()
        page.keyboard.press("Escape")
    expect(card).to_be_hidden()
    extra = [url for url in requests[before:] if not url.endswith(("/api/publication", "/api/ui-session", "/api/events/updates"))]
    assert not extra, extra

    name.click()
    expect(page.locator("#detail")).to_be_visible()
    expect(card).to_be_hidden()
    page.locator("#close").click()
    # The WLC list moved to overview cards. Its drawer must not inherit
    # a previously previewed AP's local notes, including on touch screens.
    page.locator("#nav [data-view=overview]").click()
    wlc = page.get_by_role("button", name="WLC-1 관측 조회", exact=True)
    expect(wlc).to_be_visible()
    if touch:
        wlc.tap()
    else:
        wlc.press("Enter")
    drawer = page.locator("#detailBody")
    expect(drawer).to_contain_text("WLC 요약")
    expect(drawer).to_contain_text("단말 부하")
    expect(drawer).to_contain_text("미확인")
    expect(drawer.locator(".operator-wlc-pin")).to_be_visible()
    expect(drawer).not_to_contain_text("점검 <b>메모</b>")
    page.locator("#close").click()
    page.locator("#nav [data-view=observations]").click()
    if touch:
        page.get_by_role("button", name="SITE-AP-01 빠른 미리보기").tap()
    else:
        name.focus()
    expect(card).to_be_visible()
    open_ap_mode(page, "radios")
    expect(card).to_be_hidden()
    open_ap_mode(page, "ap")
    expect(name).to_be_visible()
    # A forward wall-clock jump can otherwise trigger a normal publication
    # refresh that closes the preview before this specific stale-data assertion.
    expect(page.locator("#operator-display-freeze")).to_have_count(0)
    page.clock.set_fixed_time(datetime.now(timezone.utc)+timedelta(seconds=140))
    if touch:
        page.get_by_role("button", name="SITE-AP-01 빠른 미리보기").tap()
    else:
        name.focus()
    expect(card).to_contain_text("미측정")
    expect(card).to_contain_text("최신 관측 미확인")
    expect(card).not_to_contain_text("0대")
    assert not errors, errors


def main():
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp)
        now = int(time.time())
        store = Store(root/"records", mode="diagnostic")
        ident = "site:02:00:00:00:00:01"
        rows = [Radio(ident+":0",ident,"SITE-AP-01","WLC-1","5GHz",36,now,
                      35,5,-96,0,source="aos8-cli-unvalidated")]
        store.save_batch(rows)
        view = DiagnosticView(store, lambda: now)
        view.publish({},[(r.radio_id,now) for r in rows])
        with server(root/"desktop") as (url,token,devices), patch.object(devices.operations.diagnostics,"view",return_value=view):
            devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1"])
            ops = devices.operations
            ops.focus.set_location(ops.interests.ap_fingerprint(ident),"합성 위치 A")
            with pw.chromium.launch() as browser:
                page = browser.new_page(viewport={"width":390,"height":840}, has_touch=True, is_mobile=True)
                page.goto(url+"#settings="+token)
                check(page, touch=True)
                assert not devices.monitor.requests
                print(f"Chromium {browser.version}: Desktop touch, no device requests")
        with service_fixture(root/"service",view) as (url,cert):
            with pw.chromium.launch(args=["--ignore-certificate-errors-spki-list="+fixture_spki(cert)]) as browser:
                page = browser.new_page(viewport={"width":1200,"height":850})
                login(page,url,"operator")
                check(page)
                print("Authenticated Service hover, keyboard, dismissal and existing detail")


if __name__ == "__main__":
    main()
