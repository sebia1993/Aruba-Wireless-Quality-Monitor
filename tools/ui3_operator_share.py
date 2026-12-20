"""Exercise the user-triggered clipboard and recorded durations over loopback only."""
from tools.ui3_routes import open_ap_mode, open_wlc_card
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture, fixture_spki, login
from tools.ui3_incident_rf_filters import service_fixture
from tools.ui3_wlc_scope_tabs import synthetic_view
from tools.ui3_routes import open_secondary


def assert_copy(page, scope, expected=None):
    button = scope.locator("button.operator-share-copy").first
    button.click()
    expect(button).to_have_text("복사됨 ✓")
    text = page.evaluate("navigator.clipboard.readText()")
    lines = text.splitlines()
    assert len(lines) == 3 and lines[0].startswith("[AWQM]"), text
    assert "실제 서비스 영향 미확인" in lines[-1]
    assert not any(private in text for private in ["DEMO-BROWSER", "WLC-1", "fixture", "http", "02:00:00", "settings="])
    if expected is not None:
        assert expected in text, text
    return text


def assert_incident_line(page, kind):
    button = page.locator("#detailBody").get_by_role("button", name="장애 한 줄 복사", exact=True)
    button.focus()
    button.press("Enter")
    expect(button).to_have_text("복사됨 ✓")
    text = page.evaluate("navigator.clipboard.readText()")
    assert text.startswith("[AWQM] " + kind + ": "), text
    assert len(text.splitlines()) == 1 and text.endswith("서비스 영향 미확인"), text
    assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} KST", text), text
    assert not any(x in text for x in ("DEMO-BROWSER", "TEST-FIRST", "WLC-1", "192.0.2.", "fixture", "http", "settings=")), text


def verify_service_wlc(pw):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        view = synthetic_view(root / "records")
        with service_fixture(root / "service", view) as (url, cert), pw.chromium.launch(args=[
            "--ignore-certificate-errors-spki-list=" + fixture_spki(cert)
        ]) as browser:
            context = browser.new_context(permissions=["clipboard-read", "clipboard-write"])
            page = context.new_page()
            page.set_default_timeout(6500)
            login(page, url, "operator")
            open_wlc_card(page)
            assert_incident_line(page, "WLC SSH")
            page.keyboard.press("Escape")
            page.locator('#nav [data-view="observations"]').click()
            open_ap_mode(page, "ap")
            page.locator("#content").get_by_role("button", name="TEST-FIRST-AP", exact=True).click()
            page.locator("#detailBody").get_by_role("tab", name="이력·조치", exact=True).click()
            assert_incident_line(page, "AP 대표 Radio")
            context.close()


def verify(browser):
    with TemporaryDirectory() as root, server(Path(root) / "desktop") as (base, token, devices):
        devices.dispatch(dict(action="configure", username="fixture", password="fixture-only",
                              remember=False, hosts=["192.0.2.1"]))
        view = fixture(Path(root) / "records")
        context = browser.new_context(viewport={"width":1366,"height":768}, permissions=["clipboard-read","clipboard-write"])
        page = context.new_page()
        page.set_default_timeout(6500)
        errors = []
        page.on("pageerror", lambda exc: errors.append(exc.message))
        with patch.object(devices.operations.diagnostics, "view", return_value=view):
            page.goto(base + "#settings=" + token)
            page.locator("#nav [data-view=observations]").click()
            open_ap_mode(page, "radios")
            p=page.locator("#content")
            p.locator("button[data-focus-key^='radio-']").first.click()
            out=page.locator("#detailBody")
            assert_copy(page,out)
            expect(out.locator(".operator-rf-brief")).to_be_visible()
            page.keyboard.press("Escape")
            open_ap_mode(page, "ap")
            ap = p.locator("button[data-focus-key^='obs-ap-']").first
            name = ap.inner_text()
            bssid = "02:BB:00:11:22:33"
            devices.monitor.states["WLC-1"] = {"tables":{
                "SSID / BSSID": (("AP", "SSID", "BSSID", "Band"), (
                    (name, "synthetic", bssid, "5GHz"), (name, "unidentified", "미확인", "5GHz"),
                )),
            }}
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/analysis") and
                                      r.request.post_data_json["source"].startswith("/api/observations/ap?")) as detail:
                ap.click()
            sections = detail.value.json()
            assert sections["ssids"]["available"], (name, sections["ap_name"],
                sections["controller"], devices.operations.desktop_observation_cache()["bss_rows"])
            expect(out.locator(".operator-rf-brief")).to_be_visible()
            out.get_by_role("tab", name="이력·조치", exact=True).click()
            assert_incident_line(page, "AP 대표 Radio")
            for tab, label, value in (("현재 상태", "AP 이름 복사", name),
                                      ("단말·SSID", "BSSID 복사", bssid)):
                out.get_by_role("tab", name=tab, exact=True).click()
                copy_field = out.get_by_role("button", name=label, exact=True)
                expect(copy_field).to_have_count(1)
                expect(copy_field).to_be_visible()
                copy_field.click()
                expect(copy_field).to_have_text("✓")
                assert page.evaluate("navigator.clipboard.readText()") == value
            expect(out.locator(".operator-field-copy-button")).to_have_count(2)
            expect(page.locator("#operator-current-page-link")).to_have_count(0)
            page.evaluate("""() => {
                const native=navigator.clipboard.writeText.bind(navigator.clipboard);
                navigator.clipboard.writeText=()=>{throw Error("synthetic unavailable");};
                window.fixtureRestoreClipboard=()=>{navigator.clipboard.writeText=native;};
            }""")
            assert_copy(page,out)
            page.evaluate("window.fixtureRestoreClipboard()")
            page.keyboard.press("Escape")
            # The fixture's latest RF record is one second after its base
            # snapshot. A fast page must not request it before it exists.
            page.wait_for_function("at => Date.now() >= at", arg=view.clock()*1000)
            open_secondary(page,"incidents")
            page.locator("[data-inc-tab=history]").click()
            records=page.locator("#incidents-history-host table")
            expect(records.locator("tbody tr").first).to_be_visible()
            assert_copy(page, records, "기록상 관측")
            record=records.get_by_role("button",name="DEMO-BROWSER-0102")
            record.click()
            out.get_by_role("button",name="장애 이력 상세",exact=True).click()
            assert_copy(page,out,"기록상 관측")
            assert_incident_line(page, "AP RF 이력")
            expect(out.locator(".operator-duration")).to_contain_text("방금 관측")
            page.keyboard.press("Escape")
            open_wlc_card(page)
            assert_incident_line(page, "WLC SSH")
            assert not errors, errors
            assert not devices.monitor.requests
        context.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        with pw.chromium.launch() as browser:
            verify(browser)
        verify_service_wlc(pw)
    print("Operator share Chromium: PASS (existing redaction, one-line AP, incident and authenticated WLC)")
