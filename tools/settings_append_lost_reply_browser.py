"""S08: committed registration with a lost browser response, synthetic handles only."""
from concurrent.futures import Future
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright

from awqm.device_monitor import DeviceMonitor, _initial
from awqm.registration_preview import _AttemptStop
from tools.desktop_http_fixture import server


OLD = tuple(f"192.0.2.{n}" for n in range(1, 5))
NEW = "192.0.2.5"
PIN = "SHA256:" + "A" * 43


def run(*, first=False):
    starts = []
    sent = []
    def forbid(*args, **kwargs):
        raise AssertionError("No device transport allowed")
    def inspect(profiles, host, user, password, *, stop, timeout, retain):
        assert (host, user, password) == (NEW, "fixture", "fixture-only")
        with profiles._database() as db:
            db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)", (host, PIN))
        assert retain(host, PIN, "verified_wlc", Mock(host_key_fingerprint=PIN),
                      _AttemptStop(stop, monotonic()+timeout))
        return "verified_wlc", PIN
    def start(watch, profile, password, prepared):
        starts.append(profile.host)
        prepared.close()
        with watch._lock:
            watch._states[profile.id] = dict(_initial(profile), running=True, status="조회 완료")
        f = Future()
        f.set_result("success")
        return f
    with (TemporaryDirectory() as temp, sync_playwright() as pw,
          server(Path(temp), monitor_factory=lambda _: DeviceMonitor(session_factory=forbid)) as (base, token, devices),
          pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as br,
          patch("awqm.device_web.inspect_unregistered_connection", side_effect=inspect),
          patch.object(DeviceMonitor, "start_reviewed", start)):
        if not first:
            devices.profiles.configure_shared("fixture", "fixture-only", False, list(OLD))
        existing = devices.profiles.list()
        for old in existing:
            devices.monitor._states[old.id] = dict(_initial(old), running=True, status="조회 완료")
        prior = [devices.monitor.state(old.id) for old in existing]
        page = br.new_page(viewport={"width": 430, "height": 850}, has_touch=True)
        page.goto(base+"#settings="+token)
        from tools.ui3_routes import open_settings_category
        open_settings_category(page,"장비 및 계정")
        if first:
            page.locator("#hosts").fill(NEW)
            page.locator("#wizard-next").click()
            page.locator("#username").fill("fixture")
            page.locator("#password").fill("fixture-only")
            page.locator("#wizard-test").click()
            confirm = page.locator("#wizard-start")
        else:
            page.locator("#show-append").click()
            page.locator("#append-device-hosts").fill(NEW)
            page.locator("#append-devices").click()
            confirm = page.locator("#append-confirm-review")
        expect(confirm).to_be_enabled()
        def lose(route):
            r = route.request
            action = r.post_data_json.get("action") if r.method == "POST" else None
            if action != "commit_device_registration":
                if action in {"precheck_device_registration", "verify_device_batch", "test_all",
                              "verify_start_device_batch", "startup_begin", "start_selected", "start_all"}:
                    sent.append(action)
                route.continue_()
                return
            result = route.fetch()
            assert result.ok and result.json()["registered"] == 1, result.text()
            sent.append(r.post_data_json["action"])
            route.abort("failed")
        page.route("**/api/desktop/devices", lose)
        confirm.click()
        expect(page.locator("#test-results tr[data-id]")).to_have_count(len(existing)+1)
        feedback=page.locator("#notice" if first else "#append-device-result")
        expect(feedback).to_contain_text("저장 확정 여부를 확인할 수 없습니다")
        expect(feedback).to_contain_text("다시 저장하기 전에")
        if first:
            expect(confirm).to_be_hidden()
            expect(page.locator("#password")).to_have_value("")
        else:
            expect(confirm).to_be_disabled()
        assert [p.host for p in devices.profiles.list()] == [p.host for p in existing]+[NEW]
        assert [devices.monitor.state(old.id) for old in existing] == prior
        assert devices.profiles.shared_credentials()[1] == "fixture-only"
        assert not starts and sent == ["commit_device_registration"]
    print("S08 lost reply:", "initial registration" if first else "append",
          "one commit, automatic list readback, no reconnect/credential change")


if __name__ == "__main__":
    run(first=True)
    run()
