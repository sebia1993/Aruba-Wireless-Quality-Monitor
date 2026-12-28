"""Synthetic loopback regression checks for live observations and table settings."""
from tools.ui3_routes import open_ap_mode, open_all_ap
from pathlib import Path
from tempfile import TemporaryDirectory
from tools.ui3_routes import start_existing_devices
from threading import Event
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.cli_response import synthetic_context
from awqm.client import bss_table
from tools.browser_bss_totals import BSS, FIXTURE, _publish
from tools.browser_device_validation import server
from tools.browser_validation import fixture


def change_column(page, schema, name):
    page.locator(f'.column-settings[data-schema="{schema}"]').click()
    dialog = page.locator("dialog.column-editor")
    dialog.get_by_role("checkbox", name=name, exact=True).check()
    dialog.get_by_role("button", name="적용", exact=True).click()
    expect(dialog).not_to_be_attached()


def check_service_storage(browser):
    # Two live documents, same user, same origin. Each edits a different table.
    with browser.new_context() as context:
        context.route("https://ui.invalid/**", lambda route: route.fulfill(
            content_type="text/html", body='<body data-host="service"></body>'))
        assets = Path(__file__).resolve().parents[1] / "awqm" / "static"

        def mount():
            page = context.new_page()
            page.goto("https://ui.invalid/")
            page.evaluate("""() => {
                document.body.dataset.preferenceScope = 'a'.repeat(64);
                window.awqmCheckSession = async () => true;
            }""")
            page.add_script_tag(path=assets / "diagnostic-dom.js")
            page.evaluate("""() => {
                for (const key of ["obs-wlc","obs-radios"]) {
                    const headers = Array.from({length:key==="obs-wlc"?10:14},(_, i)=>"Field "+i);
                    document.body.append(AwqmDiagnosticDom.table(headers, [headers], key));
                }
            }""")
            # A schema-width mismatch suppresses the editor; fail at the fixture boundary.
            for schema in ("obs-wlc", "obs-radios"):
                expect(page.locator(f'.column-settings[data-schema="{schema}"]')).to_be_enabled()
            return page

        first, second = mount(), mount()
        change_column(first, "obs-radios", "Field 6")
        change_column(second, "obs-wlc", "Field 9")
        restored = mount()
        def header(page, schema, name):
            return page.locator(f'table[data-column-schema="{schema}"]').get_by_role(
                "columnheader", name=name, exact=True)
        expect(header(restored, "obs-radios", "Field 6")).to_have_count(1)
        expect(header(restored, "obs-wlc", "Field 9")).to_have_count(1)
        # A stale account cannot reset its previous owner's settings.
        restored.evaluate("window.awqmCheckSession = async () => false")
        assert restored.evaluate("AwqmDiagnosticDom.resetColumns().then(() => false, () => true)")
        expect(header(mount(), "obs-radios", "Field 6")).to_have_count(1)
        restored.evaluate("window.awqmCheckSession = async () => true")
        restored.evaluate("AwqmDiagnosticDom.resetColumns()")
        expect(header(mount(), "obs-radios", "Field 6")).to_have_count(0)
        # Legacy single-object storage remains readable after an upgrade.
        restored.evaluate("""() => localStorage.setItem("awqm-columns-v1-"+"a".repeat(64),
          JSON.stringify({"obs-radios": {version:1,order:["noise"],hidden:[]}}))""")
        expect(header(mount(), "obs-radios", "Field 6")).to_have_count(1)


def check_desktop(browser, root, view):
    with server(root) as (base, token, devices), patch.object(
            devices.operations.diagnostics, "view", return_value=view), browser.new_context() as context:
        devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1"])
        page = context.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(base + "devices#settings=" + token)
        finished=Event()
        finish=devices._finish_sequence
        def signal_finish(*args, **kwargs):
            try:
                finish(*args, **kwargs)
            finally:
                finished.set()
        with patch.object(devices, "_finish_sequence", side_effect=signal_finish):
            start_existing_devices(page)
            assert finished.wait(5), "synthetic WLC start batch did not finish"
        # Acknowledgment/navigation can precede publication of the very
        # fast synthetic batch. Read once after completion, do not add a
        # device start or depend on the next background poll.
        page.evaluate("window.awqmRefreshDevices()")
        expect(page.locator("#test-summary")).to_contain_text("수집 중 1대")
        calls = list(devices.monitor.requests)
        assert calls == [("WLC-1", False)], calls
        state = devices.monitor.states["WLC-1"]
        state["tables"]["AP"] = (("AP", "IP", "그룹", "모델", "상태", "활성"), [
            ("LAB-AP-X", "192.0.2.1", "LAB", "LAB", "OK", "YES"),
            ("LAB-AP-Y", "192.0.2.2", "LAB", "LAB", "OK", "YES")])

        def publish(rows):
            state = devices.monitor.states["WLC-1"]
            state["tables"]["SSID / BSSID"] = (("AP", "SSID", "BSSID", "대역", "채널", "연결 수"), rows)
            state["row_filter_keys"]["SSID / BSSID"] = tuple({"band": row[3], "ssid": row[1]} for row in rows)

        def count(n):
            publish([("DEMO-BROWSER-0001", f"SYNTH-{i:03}", f"02:00:00:00:00:{i:02x}",
                      "5GHz", "44", "1") for i in range(n)])

        def ready():
            page.locator('.obs-hub-body[aria-busy=false]').wait_for()

        def tab(key):
            open_ap_mode(page, key)
            ready()

        def refresh():
            page.get_by_role("button", name="새로고침", exact=True).click()
            ready()

        page.locator('#nav [data-view="observations"]').click()
        tab("ap")
        open_all_ap(page)
        # Start can open the default AP view before this synthetic cache update.
        refresh()
        # Unidentified cache entries stay out of the verified physical AP list.
        expect(page.locator('table[data-column-schema="obs-ap"]')).not_to_contain_text("LAB-AP-X")
        expect(page.locator('table[data-column-schema="obs-ap"]')).not_to_contain_text("LAB-AP-Y")
        expect(page.locator(".obs-unidentified-box .table-wrap").filter(has_text="활성 목록")).to_have_count(0)
        tab("radios")
        radio = page.locator('table[data-column-schema="obs-radios"] tbody tr')
        query = page.locator("#obs-hub-query")
        expect(query).to_have_attribute("placeholder", "AP명 · 설치 위치 · WLC · 대역")
        # Same event loop turn: global scope changes before the search debounce.
        page.evaluate("""() => {
            const query = document.getElementById('obs-hub-query'), wlc = document.getElementById('global-wlc');
            query.value='DEMO-BROWSER-0001';
            query.dispatchEvent(new Event('input'));
            wlc.value='WLC-1';
            wlc.dispatchEvent(new Event('change'));
        }""")
        ready()
        expect(query).to_have_value("DEMO-BROWSER-0001")
        expect(radio).to_have_count(1)
        radio.locator("td:visible").nth(1).click()
        refresh()
        expect(page.locator("tr.row-selected")).to_contain_text("DEMO-BROWSER-0001")
        query.fill("DEMO-BROWSER-0002")
        query.press("Enter")
        ready()
        expect(page.locator("tr.row-selected")).to_have_count(0)
        other = context.new_page()
        other.goto(base + "#settings=" + token)
        # Let startup restore the saved view on its own. Clicking the menu
        # before startup finishes can open the default AP view and overwrite
        # the saved route, so it would not measure persistence.
        expect(other.locator('#ap-mode-radios')).to_have_attribute("aria-pressed", "true")
        expect(other.locator('table[data-column-schema="obs-radios"]')).to_be_visible()
        # The second session edits the AP schema; actually open AP from the persisted Radio tab.
        open_ap_mode(other, "ap")
        open_all_ap(other)
        other.locator(".ap-metadata-filters > summary").press("Enter")
        expect(other.locator('.column-settings[data-schema="obs-ap"]')).to_be_enabled()
        change_column(page, "obs-radios", "NF dBm")
        change_column(other, "obs-ap", "모델 / 그룹")
        assert set(devices.profiles.display_preferences()["columns"]) == {"obs-ap", "obs-radios"}
        other.close()
        count(103)
        page.get_by_role("button", name="SSID·BSSID 검색 열기").click()
        ready()
        bss = page.locator('table[data-column-schema="obs-ssids"] tbody tr')
        expect(page.locator("#obs-hub-ssid option")).to_have_count(104)
        expect(page.locator(".obs-hub-body")).to_contain_text("상위 100개")
        page.locator("#obs-hub-ssid").select_option("exact:SYNTH-102")
        ready()
        expect(bss).to_have_count(1)
        expect(bss).to_contain_text("SYNTH-102")
        bss.locator("td").first.click()
        refresh()
        expect(page.locator("#obs-hub tr.row-selected")).to_contain_text("SYNTH-102")
        page.locator("#obs-hub-ssid").select_option("all:")
        ready()
        for n, page_number, after, expected in ((103, 3, 50, 50), (51, 2, 0, 0), (0, 1, 1, 1)):
            count(n)
            refresh()
            for _ in range(1, page_number):
                page.locator(".obs-hub-body .pager button").last.click()
                ready()
            count(after)
            refresh()
            expect(bss).to_have_count(expected)
            tab("ap")
            tab("ssids")
            expect(bss).to_have_count(expected)
        text = FIXTURE.read_text(encoding="utf-8")
        _publish(devices, text)
        parsed = bss_table(text, context=synthetic_context(BSS))
        publish([(r["ap_name"], r["ssid"], r["bssid"], r["band"], r["channel"], r["clients"]) for r in parsed])
        page.evaluate("window.awqmRefreshDevices()")
        refresh()
        warning = page.locator("#obs-hub .bss-mismatch")
        expect(warning).to_contain_text("단말 수 일부 불일치")
        hint = warning.get_by_label("단말 수 차이 안내")
        expect(warning.locator(".operator-help p")).to_be_hidden()
        hint.press("Enter")
        expect(warning.locator(".operator-help p")).to_be_visible()
        expect(warning.locator(".operator-help p")).to_contain_text("페이지")
        hint.press("Enter")
        warning.get_by_role("button", name="수집 원문 보기").click()
        expect(page.locator("#capture-bss-totals")).to_be_visible()
        expect(page.locator("#capture-bss-totals dd")).to_have_text(["3", "9", "−6"])
        page.locator("#capture-close").click()
        # A successful, zero-row response can still report associations.
        empty = "\n".join(line for line in text.splitlines() if not line.startswith("02:"))
        _publish(devices, empty.replace("Num APs:2", "Num APs:0") + "\n")
        publish([])
        page.evaluate("window.awqmRefreshDevices()")
        refresh()
        expect(bss).to_have_count(0)
        expect(warning).to_contain_text("단말 수 일부 불일치")
        warning.get_by_role("button", name="수집 원문 보기").click()
        expect(page.locator("#capture-bss-totals dd")).to_have_text(["0", "9", "−9"])
        page.locator("#capture-close").click()
        assert not errors and devices.monitor.requests == calls, errors


def verify():
    with TemporaryDirectory() as tmp, sync_playwright() as pw:
        root = Path(tmp).resolve()
        browser = pw.chromium.launch()
        try:
            check_desktop(browser, root / "desktop", fixture(root))
            check_service_storage(browser)
        finally:
            browser.close()


if __name__ == "__main__":
    verify()
    print("PASS UI3 live observations and independent table preferences")
