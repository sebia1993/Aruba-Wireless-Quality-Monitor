"""S01/S03/S04 browser slice. No device connections or automatic starts."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.device_monitor import DeviceMonitor
from tools.desktop_http_fixture import server
from tools.ui3_settings_three_tabs import verify

PIN = "SHA256:" + "A" * 43
ADDRESSES = [f"192.0.2.{i}" for i in range(11, 21)]


def run(*, commit):
    def never_connect(*_args, **_kwargs):
        raise AssertionError("no device connections in this test")

    def probe(profiles, host, username, password, *, stop, timeout):
        assert host in ADDRESSES and username == "fixture" and password == "fixture-only"
        assert not stop.is_set() and timeout > 0
        seen.append(host)
        if host == ADDRESSES[-1]:
            return "auth_failed", None
        with profiles._database() as db:
            db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)", (host, PIN))
        if host == ADDRESSES[-2]:
            return "role_unknown", PIN
        return ("verified_mm" if host in ADDRESSES[:2] else "verified_wlc"), PIN

    with (TemporaryDirectory() as temp, sync_playwright() as pw,
          server(Path(temp), monitor_factory=lambda _profiles: DeviceMonitor(session_factory=never_connect))
          as (base, token, devices), pw.chromium.launch(
              executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser,
          patch("awqm.device_web.inspect_unregistered_connection", side_effect=probe)):
        seen = []
        profiles = devices.profiles
        page = browser.new_page()
        posts = []
        page.on("request", lambda r: posts.append(json.loads(r.post_data or "{}").get("action"))
                if r.method == "POST" and r.url.endswith("/api/desktop/devices") else None)
        page.goto(base + "#settings=" + token)
        verify(page)
        page.locator("#hosts").fill(",\t".join(ADDRESSES))
        page.locator("#wizard-next").click()
        page.locator("#username").fill("fixture")
        page.locator("#password").fill("fixture-only")
        confirm = page.locator("#wizard-start")
        expect(confirm).to_be_hidden()
        page.get_by_role("button", name="연결 확인", exact=True).click(timeout=3000)
        expect(page.locator("#wizard-review-summary")).to_contain_text("연결 확인 10대 · 확인 필요 2대")
        expect(page.locator("#wizard-review-rows li").first).to_contain_text("유형 확인 필요")
        expect(page.locator("#wizard-review-rows li").nth(1)).to_contain_text("로그인 거부")
        assert profiles.list() == [] and profiles.default_username() == ""
        assert posts.count("precheck_device_registration") == 1
        assert "commit_device_registration" not in posts

        assert seen == ADDRESSES
        if commit:
            expect(confirm).to_have_text("10대 모두 등록")
            confirm.click()
            expect(page.locator("#notice")).to_contain_text("장비 10대를 등록했습니다")
            expect(page.locator("#first-controller-wizard")).to_be_hidden()
            expect(page.locator("#password")).to_have_value("")
            restored = profiles.device_batch_reviews()
            displayed=page.locator("#test-results tr[data-id]")
            expect(displayed).to_have_count(10)
            expect(displayed.first).to_contain_text("유형 확인 필요")
            expect(displayed.nth(1)).to_contain_text("로그인 거부")
            expect(displayed.nth(2)).to_contain_text("수집 시작 전")
            page.reload()
            verify(page)
            expect(displayed.first).to_contain_text("유형 확인 필요")
            expect(displayed.nth(1)).to_contain_text("로그인 거부")
            assert len(profiles.list()) == 10
            assert [restored[p.id]["state"] for p in profiles.list()] == (
                ["verified_mm"] * 2 + ["verified_wlc"] * 6 + ["role_unknown", "auth_failed"])
            assert not any(devices.monitor.state(p.id).get("running") for p in profiles.list())
            assert posts.count("commit_device_registration") == 1
            assert "start_all" not in posts and seen == ADDRESSES
            page.close()
            return

        # Editing—even reverting to the original value—invalidates UI admission.
        with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices")
                and r.request.method=="POST" and "cancel_device_registration_review" in (r.request.post_data or "")):
            page.locator("#remember").check()
        expect(confirm).to_be_hidden()
        page.locator("#remember").uncheck()
        expect(confirm).to_be_hidden()

        # Explicit rejection puts the existing shared-account protection in
        # effect. Confirm an independent fixture run in a fresh app process,
        # not by forcibly clearing that protection.
        assert seen == ADDRESSES
        page.close()


if __name__ == "__main__":
    run(commit=False)
    run(commit=True)
    print("First registration review: no roster writes before confirmation, errors first, edit revokes, ten persisted")
