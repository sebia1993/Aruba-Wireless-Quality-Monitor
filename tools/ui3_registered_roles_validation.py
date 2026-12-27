"""Synthetic first connection, held role and explicit device switch over loopback."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from tools.ui3_routes import open_settings_category, open_device_control

from playwright.sync_api import expect, sync_playwright

from awqm.hang_roles import MM
from tools.ui2_local_scale import local_server


def run():
    with TemporaryDirectory() as tmp, local_server(Path(tmp) / "profile") as (devices, wires, base, token):
        probes = []

        def probe(shell, ip):
            probes.append(ip)
            return MM, "verified"

        devices.monitor.role_gate.probe = probe
        with sync_playwright() as playwright:
            exe = os.environ.get("AWQM_VALIDATION_CHROMIUM")
            browser = playwright.chromium.launch(**({"executable_path": exe} if exe else {}))
            try:
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(error.message))
                page.goto(base + "/#settings=" + token)
                open_settings_category(page, "장비 관리")
                page.locator("#slot").select_option("WLC-1")
                open_device_control(page, "WLC-1")
                page.locator("#retry").click()
                page.wait_for_function("() => !busy && !snapshot.testing")
                open_settings_category(page, "장비 및 계정")
                proof = page.locator("#device-role-proof")
                expect(proof).to_contain_text("등록 불일치로 수집 보류")
                expect(proof).to_contain_text("확인 역할 MM")
                change = page.locator("#device-role-switch")
                page.once("dialog", lambda dialog: dialog.dismiss())
                change.click()
                expect(page.locator("#device-role")).to_have_value("wlc")
                assert probes == ["192.0.2.1"] and len(wires) == 1
                page.once("dialog", lambda dialog: dialog.accept())
                change.click()
                expect(page.locator("#device-role")).to_have_value("mm")
                expect(change).to_be_hidden()
                open_device_control(page, "WLC-1")
                page.locator("#retry").click()
                page.wait_for_function("() => !busy && !snapshot.testing")
                open_settings_category(page, "장비 및 계정")
                expect(proof).to_contain_text("확인 역할 MM")
                expect(change).to_be_hidden()
                assert probes == ["192.0.2.1"] and len(wires) == 2
                assert [cmd for w in wires for cmd in w.sent if cmd.startswith("show ")] == ["show hostname\n"]
                assert not errors, errors
                return dict(synthetic=True, role_checks=len(probes), changed_to="mm", wireless=0,
                            field_validated=False)
            finally:
                browser.close()


if __name__ == "__main__":
    print(json.dumps(run()))
