"""S01/S03/S04 browser slice using synthetic registration and collection."""
from concurrent.futures import Future
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from awqm.device_monitor import DeviceMonitor, _initial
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


def run_existing(*, missing_session=False):
    original = "192.0.2.50"
    candidate = "192.0.2.51"
    requests = []

    def never_connect(*_args, **_kwargs):
        raise AssertionError("unexpected connection")

    def probe(profiles, host, username, password, *, stop, timeout):
        requests.append((host,username))
        assert host==candidate and username=="fixture" and password=="fixture-only"
        assert not stop.is_set()
        with profiles._database() as db:
            db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)",(host,PIN))
        return "verified_wlc",PIN

    with (TemporaryDirectory() as temp, sync_playwright() as pw,
          server(Path(temp),monitor_factory=lambda _p:DeviceMonitor(session_factory=never_connect))
          as (base,token,devices), pw.chromium.launch(
              executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser,
          patch("awqm.device_web.inspect_unregistered_connection",side_effect=probe)):
        profiles=devices.profiles
        profiles.configure_shared("fixture","fixture-only",False,[original])
        [saved]=profiles.list()
        account=profiles.registration_preview_input(candidate).account_revision
        if missing_session:
            with profiles._lock:
                profiles._shared_session=None
        previous={**_initial(),"running":True,"profile":saved,"connection":"SSH 인증 성공","status":"조회 완료"}
        with devices.monitor._lock:
            devices.monitor._states[saved.id]=dict(previous)
        page=browser.new_page()
        page.goto(base+"#settings="+token)
        verify(page)
        edit=page.locator("#append-device-hosts")
        edit.fill(f"{original}, {candidate}\t{candidate}")
        page.locator("#preview-device-batch").click()
        result=page.locator("#append-device-result")
        expect(result).to_contain_text("신규 1대 · 이미 등록 1건 · 입력 중복 1건")
        assert not requests
        field=page.locator("#append-device-password")
        connect=page.locator("#append-device-inputs").get_by_role("button",name="연결 확인",exact=True)
        if missing_session:
            expect(field).to_be_visible()
            expect(connect).to_be_disabled()
            field.fill("fixture-only")
        else:
            expect(field).to_be_hidden()
        connect.click(timeout=3000)
        expect(result).to_contain_text("연결 확인 1대 · 확인 필요 0대")
        assert requests==[(candidate,"fixture")] and profiles.list()==[saved]
        assert devices.monitor.state(saved.id)["running"]
        scheduled=[]
        def inspect(profile, password):
            assert profile.host==candidate and password=="fixture-only"
            scheduled.append(("verify",profile.id))
            with devices.monitor._lock:
                devices.monitor._states[profile.id]=dict(
                    _initial(profile), profile=profile, registration_authenticated=True,
                    registration_fingerprint=PIN, role_check={"reason":"verified","observed":"wlc"})
            result_future=Future()
            result_future.set_result("success")
            return result_future

        def start(profile, password):
            assert profile.host==candidate and password=="fixture-only"
            scheduled.append(("start",profile.id))
            with devices.monitor._lock:
                devices.monitor._states[profile.id]=dict(_initial(profile), profile=profile,
                    running=True, status="조회 완료", connection="SSH 인증 성공")
            result_future=Future()
            result_future.set_result("success")
            return result_future

        with (patch.object(devices.monitor,"inspect_registration", side_effect=inspect),
              patch.object(devices.monitor,"start", side_effect=start),
              page.expect_request(lambda r:r.url.endswith("/api/desktop/devices")
                                and "commit_device_registration" in (r.post_data or "")) as reply):
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices")
                                    and "commit_device_registration" in (r.request.post_data or "")) as saved_request:
                page.get_by_role("button",name="1대 등록 및 수집 시작").click(timeout=3000)
            assert saved_request.value.json()["scheduled"]==1
            expect(result).to_contain_text("1대 수집 시작 요청")
            expect(page.locator("#test-results tr").filter(has_text=candidate)).to_contain_text("첫 관측 대기")
        payload=reply.value.post_data_json
        assert payload["start_confirmed"] is True
        assert not {"username","remember"}.intersection(payload)
        assert ("password" in payload) is missing_session
        expect(result).to_contain_text("1대 등록")
        expect(field).to_have_value("")
        kept,added=profiles.list()
        assert kept==saved and added.host==candidate
        assert profiles.registration_preview_input("192.0.2.52").account_revision==account
        assert devices.monitor.state(saved.id)["running"]
        assert devices.monitor.state(added.id).get("running")
        assert scheduled==[("verify",added.id),("start",added.id)]
        page.close()


if __name__ == "__main__":
    run(commit=False)
    run(commit=True)
    run_existing()
    run_existing(missing_session=True)
    print("Desktop registration review: first and existing roster, no writes before confirmation, edit revokes, safe session credential")
