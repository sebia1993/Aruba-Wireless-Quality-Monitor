"""Exercise the user-triggered clipboard and recorded durations over loopback only."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from tools.browser_device_validation import server
from tools.browser_validation import fixture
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
            page.locator("#obs-tab-radios").click()
            p=page.locator("#content")
            p.locator("button[data-focus-key^='radio-']").first.click()
            out=page.locator("#detailBody")
            assert_copy(page,out)
            expect(out.locator(".operator-rf-brief")).to_be_visible()
            page.keyboard.press("Escape")
            page.locator("#obs-tab-ap").click()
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
            for label, value in (("AP 이름 복사", name), ("BSSID 복사", bssid)):
                copy_field = out.get_by_role("button", name=label, exact=True)
                expect(copy_field).to_have_count(1)
                copy_field.click()
                expect(copy_field).to_have_text("✓")
                assert page.evaluate("navigator.clipboard.readText()") == value
            expect(out.locator(".operator-field-copy-button")).to_have_count(2)
            expect(page.get_by_role("button", name="화면 링크 복사", exact=True)).to_have_count(0)
            page.evaluate("""() => {
                const native=navigator.clipboard.writeText.bind(navigator.clipboard);
                navigator.clipboard.writeText=()=>{throw Error("synthetic unavailable");};
                window.fixtureRestoreClipboard=()=>{navigator.clipboard.writeText=native;};
            }""")
            assert_copy(page,out)
            page.evaluate("window.fixtureRestoreClipboard()")
            page.keyboard.press("Escape")
            open_secondary(page,"incidents")
            page.locator("[data-inc-tab=history]").click()
            records=page.locator("#incidents-history-host table")
            expect(records.locator("tbody tr").first).to_be_visible()
            assert_copy(page, records, "기록상 관측")
            record=records.get_by_role("button",name="DEMO-BROWSER-0102")
            record.click()
            assert_copy(page,out,"기록상 관측")
            expect(out.locator(".operator-duration")).to_contain_text("방금 관측")
            assert not errors, errors
            assert not devices.monitor.requests
        context.close()


if __name__ == "__main__":
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        verify(browser)
    print("Operator share Chromium: PASS (AP, Radio, incident, three-line redaction, recorded age)")
