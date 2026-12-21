"""S05: exact first-registration edge cases with loopback and synthetic handles."""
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
from tools.ui3_settings_three_tabs import verify

HOSTS = ("192.0.2.61", "192.0.2.62", "192.0.2.63")
PIN = "SHA256:" + "A" * 43


def scenario(pw, case):
    seen, started, handles = [], [], {}

    def forbid(*args, **kwargs):
        raise AssertionError("The test may only adopt synthetic reviewed handles")

    def inspect(profiles, host, user, password, *, stop, timeout, retain):
        assert host in HOSTS and user == "fixture" and password == "fixture-only"
        assert not stop.is_set()
        seen.append(host)
        if case == "none":
            return "unreachable", None
        if case == "first-refused":
            assert host == HOSTS[0]
            return "auth_failed", None
        with profiles._database() as db:
            db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)", (host,PIN))
        handle = handles[host] = Mock(host_key_fingerprint=PIN)
        assert retain(host,PIN,"verified_wlc",handle,_AttemptStop(stop,monotonic()+timeout))
        return "verified_wlc",PIN

    def start(watch, profile, password, prepared):
        assert prepared.binding[0] == profile.host
        if case == "one-start-failed" and profile.host == HOSTS[1]:
            raise RuntimeError("synthetic worker launch failed")
        started.append(profile.host)
        with watch._lock:
            watch._states[profile.id]=dict(_initial(profile),profile=profile,running=True,
                                           status="조회 완료",connection="SSH 인증 성공")
        prepared.close()
        future=Future()
        future.set_result("success")
        return future

    with (TemporaryDirectory() as temp,
          server(Path(temp), monitor_factory=lambda _: DeviceMonitor(session_factory=forbid)) as
          (base,token,devices), pw.chromium.launch(
              executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser,
          patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect),
          patch.object(DeviceMonitor,"start_reviewed",start)):
        page=browser.new_page()
        page.goto(base+"#settings="+token)
        verify(page)
        page.locator("#hosts").fill("\n".join(HOSTS))
        page.locator("#wizard-next").click()
        page.locator("#username").fill("fixture")
        page.locator("#password").fill("fixture-only")
        page.get_by_role("button",name="연결 확인",exact=True).click()
        summary=page.locator("#wizard-review-summary")
        expect(summary).to_contain_text("연결 확인 3대")
        review=page.locator("#wizard-review-rows")
        if case == "first-refused":
            expect(review.locator("li").first).to_contain_text("로그인 거부")
            expect(review.get_by_text("미시도 대기")).to_have_count(2)
        begin=page.locator("#wizard-start")
        healthy=case in ("all","one-start-failed")
        if healthy:
            expect(summary).not_to_contain_text("확인 필요")
            expect(begin).to_have_text("3대 등록 및 수집 시작")
        else:
            expect(summary).to_contain_text("확인 필요 3대")
            expect(begin).to_have_text("3대 모두 등록")
        begin.click()
        expect(page.locator("#notice")).to_contain_text("장비 3대를 등록했습니다")
        rows=page.locator("#test-results tr[data-id]")
        expect(rows).to_have_count(3)
        if case == "one-start-failed":
            expect(page.locator("#notice")).to_contain_text("시작되지 않은 1대 확인 필요")
            expect(page.locator("#test-summary")).to_contain_text("수집 중 2대 · 확인 필요 1대")
            expect(rows.first).to_contain_text(HOSTS[1])
            expect(rows.first).to_contain_text("수집 시작 실패")
            expect(page.locator("#test-results [data-registration-review=needs-confirmation]")).to_have_count(1)
            page.reload()
            expect(rows.first).to_contain_text("수집 시작 실패")
        elif case == "all":
            expect(page.locator("#test-summary")).not_to_contain_text("확인 필요")
            expect(page.locator("#test-summary")).to_contain_text("점검 중인 장비 3 / 3대")
        else:
            expect(page.locator("#test-summary")).to_contain_text("수집 중 0대 · 확인 필요 3대")
        assert len(devices.profiles.list()) == 3
        assert tuple(seen) == (HOSTS[:1] if case == "first-refused" else HOSTS)
        assert tuple(started) == {"all":HOSTS,"one-start-failed":(HOSTS[0],HOSTS[2])}.get(case,())
        for handle in handles.values():
            handle.close.assert_called_once_with()
        print("S05:",case,"passed",flush=True)


def run():
    with sync_playwright() as playwright:
        for mode in ("none","first-refused","all","one-start-failed"):
            scenario(playwright,mode)


if __name__ == "__main__":
    run()
