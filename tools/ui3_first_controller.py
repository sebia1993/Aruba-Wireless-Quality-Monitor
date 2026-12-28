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
            # The secret is cleared before the refreshed roster arrives. The
            # hidden target can already be enabled, so wait for keyboard focus
            # on the registration result before following either next action.
            expect(page.locator("#registration-message")).to_be_focused(timeout=10000)
            assert not starts
            if approved:
                target = page.locator("#registration-overview")
                expect(target).to_be_visible()
                expect(target).to_be_enabled()
                target.press("Enter")
                expect(page.locator("#collection-target-title")).to_be_focused()
                expect(page.locator("#overview-start-options input:checked")).to_have_count(0)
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
                expect(page.locator("#operator-collection-status")).to_have_text("계정 확인 필요")
                action = page.locator("#header-collection-action")
                expect(action).to_have_text("계정 설정")
                action.click()
                expect(page.locator("#settings-device-selected-title")).to_be_focused()
                expect(page.locator("#review-shared-account")).to_be_visible()
                expect(page.locator("#review-individual-account")).to_be_visible()
                assert probes == [HOST] and not starts
            page.close()


def verify_collection_states(browser):
    """Per-WLC pause, tray pause and account protection have separate admission rules."""
    with TemporaryDirectory() as tmp, server(Path(tmp)) as (base, token, web):
        hosts = [f"192.0.2.{n}" for n in range(1, 4)]
        web.profiles.configure_shared("fixture", "fixture-only-password", False, hosts)
        web.monitor.provision_existing_trust(hosts)
        page = browser.new_page(viewport={"width": 1366, "height": 768})
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(base + "#settings=" + token)
        badge = page.locator("#operator-collection-status")
        action = page.locator("#header-collection-action")
        panel = page.locator("#overview-device-control")
        options = panel.locator("#overview-start-options input")
        dialog = page.locator("#header-stop-confirm-popover")

        def check(status, button):
            expect(badge).to_have_text(status)
            expect(action).to_have_text(button)

        check("수집 시작 전", "수집 대상 선택")
        expect(panel.locator("#overview-start-count")).to_contain_text("기존 장비가 모두 선택")
        expect(panel.locator("input:checked")).to_have_count(3)
        assert not web.monitor.requests
        page.locator("#start-selected").click()
        check("3대 수집 중", "일시정지")
        expect(page.locator("#startup-recovery-panel")).to_contain_text("첫 수집 완료 3/3대")
        # The panel was explicitly used, so it must not close on a normal refresh.
        expect(options.first).to_be_visible()
        for n, slot in enumerate((2, 3, 1), 1):
            action.click()
            expect(dialog.locator("#header-stop-all-confirm")).to_be_visible()
            row = dialog.locator(f'li[data-controller="WLC-{slot}"]')
            row.get_by_role("button", name="일시정지", exact=True).click()
            if n < 3:
                check(f"{3-n}대 수집 중 · {n}대 일시정지", "장비별 관리")
        check("3대 일시정지 중", "재개할 장비 확인")
        expect(panel.locator("#start-selected")).to_be_hidden()
        page.reload()
        check("3대 일시정지 중", "재개할 장비 확인")
        page.set_viewport_size({"width": 390, "height": 780})
        action.click()
        expect(panel.locator("#collection-slot")).to_be_focused()
        expect(panel.locator("#pause-wlc")).to_be_in_viewport()
        assert panel.locator("#pause-wlc").evaluate("n=>n.clientWidth>=150 && n.scrollWidth<=n.clientWidth")
        expect(panel.locator("#overview-start-hold")).to_contain_text("한 대씩 선택")
        assert len(web.monitor.requests) == 3
        panel.locator("#collection-slot").select_option("WLC-2")
        panel.locator("#pause-wlc").click()
        check("1대 수집 중 · 2대 일시정지", "장비별 관리")
        assert web.monitor.requests[3:] == [("WLC-2", False)]

        web.toggle_collection_pause(expected=web.tray_snapshot())
        page.evaluate("awqmRefreshDevices()")
        check("전체 수집 일시정지", "수집 재개")
        action.click()
        expect(panel.locator("input:checked")).to_have_count(0)
        expect(panel.locator("#overview-start-options input:enabled")).to_have_count(1)
        expect(options.nth(1)).to_be_enabled()
        panel.locator("#collection-slot").select_option("WLC-1")
        expect(panel.locator("#pause-wlc")).to_be_disabled()
        assert len(web.monitor.requests) == 4
        options.nth(1).check()
        panel.locator("#start-selected").click()
        check("1대 수집 중 · 2대 일시정지", "장비별 관리")
        assert web.monitor.requests[3:] == [("WLC-2", False)] * 2

        web.monitor.login_blocked = True
        page.evaluate("awqmRefreshDevices()")
        check("계정 확인 필요", "계정 설정")
        page.locator("#operator-collection-control").get_by_role("button", name="장비별 관리").click()
        expect(dialog.locator("#header-stop-all-confirm")).to_be_enabled()
        assert dialog.evaluate("n=>n.getBoundingClientRect().right<=innerWidth && n.scrollWidth<=n.clientWidth")
        expect(dialog.locator('li[data-controller="WLC-1"]').get_by_role("button", name="재개")).to_be_disabled()
        page.keyboard.press("Escape")
        action.click()
        expect(page.locator("#username")).to_be_focused()
        assert len(web.monitor.requests) == 5 and not errors, errors
        page.close()


if __name__ == "__main__":
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        verify(browser)
        verify_collection_states(browser)
    print("First controller keyboard, explicit startup, individual and tray resume, protected account controls PASS.")
