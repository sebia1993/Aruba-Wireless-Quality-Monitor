"""Keyboard-only first setup and explicit startup with synthetic SSH results."""
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.device_monitor import DeviceMonitor, _initial
from tools.desktop_http_fixture import server

HOST = "192.0.2.41"
PIN = "SHA256:" + "A" * 43


def verify(browser):
    for password, approved in [("wrong-fixture-password", False), ("fixture-only-password", True)]:
        probes, starts = [], []

        def review(profiles, host, username, supplied, **options):
            assert (host, username, supplied) == (HOST, "fixture", password)
            probes.append(host)
            if not approved:
                return "auth_failed", None
            with profiles._database() as db:
                db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)", (host, PIN))
            return "verified_wlc", PIN

        def start(monitor, profile, supplied, *, probe, startup, **options):
            assert approved and profile.host == HOST and supplied == password and not probe
            assert startup.registration_proofs[profile.id] == ("wlc", PIN)
            starts.append(profile.id)
            with monitor._lock:
                monitor._states[profile.id] = dict(_initial(profile), running=True, profile=profile,
                    connection="SSH 인증 성공", observation="정상 관측", status="조회 완료",
                    observed_at=time(), _startup_id=startup.id, _startup_authenticated=True,
                    _startup_first_at=time())
            done = Future()
            done.set_result("success")
            return done

        def forbid(*args, **kwargs):
            raise AssertionError("unexpected transport")

        with (TemporaryDirectory() as root,
              server(Path(root), monitor_factory=lambda _: DeviceMonitor(session_factory=forbid)) as (base, token, devices),
              patch("awqm.device_web.inspect_unregistered_connection", side_effect=review),
              patch.object(DeviceMonitor, "start", start)):
            page = browser.new_page(viewport={"width": 1366, "height": 768})
            page.goto(base + "#settings=" + token)
            page.locator("#nav [data-view=settings]").press("Enter")
            wizard = page.locator("#first-controller-wizard")
            expect(wizard).to_be_visible()
            expect(wizard).to_have_attribute("data-step", "1")
            expect(page.locator("#username")).to_be_hidden()
            next_step = page.locator("#wizard-next")
            expect(next_step).to_be_disabled()
            expect(next_step).to_be_in_viewport(ratio=.99)
            page.locator("#hosts").fill(HOST + "\n\tinvalid")
            expect(next_step).to_be_enabled()
            next_step.press("Enter")
            expect(page.locator("#wizard-address-result")).to_contain_text("2행 2번째")
            expect(page.locator("#hosts")).to_be_focused()
            page.locator("#hosts").fill(HOST)
            expect(next_step).to_be_in_viewport(ratio=.99)
            expect(next_step).to_be_enabled()
            next_step.press("Enter")
            expect(wizard).to_have_attribute("data-step", "2")
            expect(page.locator("#username")).to_be_focused()
            assert not probes and not starts
            page.keyboard.type("fixture")
            page.keyboard.press("Tab")
            page.keyboard.type(password)
            expect(page.locator("#wizard-test")).to_be_enabled()
            page.locator("#wizard-test").press("Enter")
            expect(wizard).to_have_attribute("data-step", "3")
            confirm = page.locator("#wizard-start")
            expect(confirm).to_be_focused()
            assert probes == [HOST] and not starts and not devices.profiles.list()
            expect(page.locator("#wizard-review-rows")).to_contain_text("조회 확인" if approved else "로그인 거부")
            expect(confirm).to_be_enabled()
            confirm.press("Enter")
            expect(page.locator("#password")).to_have_value("")
            assert not starts
            if approved:
                target = page.locator("#registration-overview")
                # The secret is cleared before the confirmed roster arrives.
                # Pressing Enter on a disabled button does not navigate.
                expect(target).to_be_enabled()
                target.press("Enter")
            else:
                expect(page.locator("#registration-overview")).to_be_hidden()
                page.locator("#settings-device-overview").click()
            expect(wizard).to_be_hidden()
            expect(page.locator("#overview-device-control")).to_be_visible()
            expect(page.locator("#collection-slot")).to_have_value("WLC-1")
            begin = page.locator("#start-selected")
            expect(begin).to_be_disabled()
            assert not starts
            if approved:
                choice = page.locator("#overview-start-options input")
                expect(choice).to_be_enabled()
                choice.press("Space")
                expect(choice).to_be_checked()
                assert not starts
                expect(begin).to_be_enabled()
                begin.press("Enter")
                expect(page.locator("#device-control-state")).to_contain_text("첫 수집 완료", timeout=12000)
                assert starts == ["WLC-1"]
            else:
                expect(begin).to_be_disabled()
                expect(page.locator("#overview-start-hold")).to_contain_text("공통 계정 보호")
                assert not starts
            page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        verify(browser)
    print("First controller keyboard: review, save and explicit startup are separate.")
