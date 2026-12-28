"""S01/S03/S04 browser slice using synthetic registration and collection."""
from concurrent.futures import Future
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from time import monotonic
from awqm.registration_preview import _AttemptStop

from playwright.sync_api import expect, sync_playwright

from awqm.device_monitor import DeviceMonitor, _initial
from tools.desktop_http_fixture import server
from tools.ui3_settings_three_tabs import verify

PIN = "SHA256:" + "A" * 43
ADDRESSES = [f"192.0.2.{i}" for i in range(11, 21)]


def review_ten_devices(page):
    """Measure the serial precheck separately from the subsequent UI update."""
    def is_review(response):
        request = response.request
        return (request.method == "POST" and response.url.endswith("/api/desktop/devices")
                and request.post_data_json.get("action") == "precheck_device_registration")

    started = monotonic()
    with page.expect_response(is_review, timeout=10000) as pending:
        page.get_by_role("button", name="연결 한 번 확인", exact=True).click(timeout=3000)
    response = pending.value
    received = monotonic()
    assert response.status == 200, response.status
    expect(page.locator("#wizard-review-summary")).to_contain_text(
        "연결 확인 완료 8대 · 확인 필요 2대", timeout=5000)
    print(f"Ten-device review response {received-started:.3f}s, summary confirmed {monotonic()-received:.3f}s later")


def run(*, commit, transfer=False):
    starts = []
    def start_reviewed(watch,profile,password,prepared):
        assert transfer and profile.host in ADDRESSES[:8] and password=="fixture-only"
        assert prepared.binding[0]==profile.host
        starts.append(profile.host)
        with watch._lock:
            watch._states[profile.id]=dict(_initial(profile), profile=profile,
                 running=True, status="조회 완료", connection="SSH 인증 성공")
        prepared.close()
        result=Future()
        result.set_result("success")
        return result

    def never_connect(*_args, **_kwargs):
        raise AssertionError("no device connections in this test")

    def probe(profiles, host, username, password, *, stop, timeout, retain=None):
        assert host in ADDRESSES and username == "fixture" and password == "fixture-only"
        assert not stop.is_set() and timeout > 0
        seen.append(host)
        if host == ADDRESSES[-1]:
            return "auth_failed", None
        with profiles._database() as db:
            db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)", (host, PIN))
        if host == ADDRESSES[-2]:
            return "role_unknown", PIN
        role = "verified_mm" if host in ADDRESSES[:2] else "verified_wlc"
        if transfer:
            assert retain(host,PIN,role,Mock(host_key_fingerprint=PIN),_AttemptStop(stop,monotonic()+timeout))
        return role,PIN

    with (TemporaryDirectory() as temp, sync_playwright() as pw,
          server(Path(temp), monitor_factory=lambda _profiles: DeviceMonitor(session_factory=never_connect))
          as (base, token, devices), pw.chromium.launch(
              executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser,
          patch("awqm.device_web.inspect_unregistered_connection", side_effect=probe),
          patch.object(DeviceMonitor,"start_reviewed",start_reviewed)):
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
        review_ten_devices(page)
        expect(page.locator("#wizard-review-summary")).to_contain_text("연결 확인이 필요한 2대도 포함됩니다.")
        expect(page.locator("#wizard-status")).to_contain_text("정기 수집은 시작되지 않습니다.")
        expect(page.locator("#wizard-review-rows li").first).to_contain_text("유형 확인 필요")
        expect(page.locator("#wizard-review-rows li").nth(1)).to_contain_text("로그인 거부")
        assert profiles.list() == [] and profiles.default_username() == ""
        assert posts.count("precheck_device_registration") == 1
        assert "commit_device_registration" not in posts

        assert seen == ADDRESSES
        if commit:
            expect(confirm).to_have_text("10대 목록에 저장")
            confirm.click()
            expect(page.locator("#notice")).to_contain_text("장비 10대를 등록했습니다")
            expect(page.locator("#first-controller-wizard")).to_be_hidden()
            expect(page.locator("#password")).to_have_value("")
            restored = profiles.device_batch_reviews()
            displayed=page.locator("#test-results tr[data-id]")
            expect(displayed).to_have_count(10)
            expect(displayed.first).to_contain_text("유형 확인 필요")
            expect(displayed.nth(1)).to_contain_text("로그인 거부")
            expect(page.locator("#registration-overview")).to_be_hidden()
            expect(page.locator("#registration-counts")).to_contain_text("수집 시작 가능 0대")
            expect(page.locator("#registration-account")).to_be_visible()
            expect(page.locator("#registration-defaults")).to_contain_text("AWQM 전체 알림")
            expect(page.locator("#registration-defaults")).to_contain_text("예약 백업")
            expect(displayed.nth(2)).to_contain_text("수집 시작 전")
            page.reload()
            verify(page)
            expect(displayed.first).to_contain_text("유형 확인 필요")
            expect(displayed.nth(1)).to_contain_text("로그인 거부")
            expect(displayed.nth(1).get_by_role("button",name="MM로 선택",exact=True)).to_have_count(0)
            expect(displayed.nth(2).get_by_role("button",name="WLC로 선택",exact=True)).to_have_count(0)
            displayed.first.get_by_role("button",name="MM로 선택",exact=True).click()
            expect(displayed.first).to_contain_text("MM 선택 · 조회 확인 전")
            expect(displayed.first.get_by_role("button",name="선택 유형 재확인")).to_be_visible()
            assert len(profiles.list()) == 10
            assert [restored[p.id]["state"] for p in profiles.list() if p.id in restored] == (
                (["verified_mm"] * 2 + ["verified_wlc"] * 6) + ["role_unknown", "auth_failed"])
            assert [p.host for p in profiles.list() if devices.monitor.state(p.id).get("running")] == (
                [])
            assert starts == ([])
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


def run_existing(*, missing_session=False, leave_review=False):
    original = "192.0.2.50"
    candidate = "192.0.2.51"
    requests = []

    def never_connect(*_args, **_kwargs):
        raise AssertionError("unexpected connection")

    shell = Mock(host_key_fingerprint=PIN)
    def probe(profiles, host, username, password, *, stop, timeout, retain):
        requests.append((host,username))
        assert host==candidate and username=="fixture" and password=="fixture-only"
        assert not stop.is_set()
        with profiles._database() as db:
            db.execute("INSERT OR IGNORE INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)",(host,PIN))
        assert retain(host,PIN,"verified_wlc",shell,_AttemptStop(stop,monotonic()+timeout))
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
        page.locator("#show-append").click()
        edit=page.locator("#append-device-hosts")
        edit.fill(f"{original}, {candidate}\t{candidate}")
        page.locator("#preview-device-batch").click()
        result=page.locator("#append-device-result")
        expect(result).to_contain_text("신규 1대 · 이미 등록 1건 · 입력 중복 1건")
        assert not requests
        field=page.locator("#append-device-password")
        connect=page.locator("#append-device-inputs").get_by_role("button",name="연결 한 번 확인",exact=True)
        if missing_session:
            expect(field).to_be_visible()
            expect(connect).to_be_disabled()
            field.fill("fixture-only")
        else:
            expect(field).to_be_hidden()
        collection_tab=page.get_by_role("tab",name="수집 주기",exact=True)
        if leave_review and missing_session:
            def stay_with_password(dialog):
                assert "연결 확인" in dialog.message
                dialog.dismiss()
            page.once("dialog",stay_with_password)
            collection_tab.click()
            expect(field).to_be_visible()
            expect(field).to_have_value("fixture-only")
            assert not requests
        connect.click(timeout=3000)
        expect(result).to_contain_text("연결 확인 완료 1대 · 확인 필요 0대")
        assert requests==[(candidate,"fixture")] and profiles.list()==[saved]
        assert devices.monitor.state(saved.id)["running"]
        if leave_review:
            def stay_with_review(dialog):
                assert "연결 확인" in dialog.message
                dialog.dismiss()
            page.once("dialog",stay_with_review)
            collection_tab.click()
            expect(page.get_by_role("button",name="1대 목록에 저장")).to_be_visible()
            assert not shell.close.called
            page.once("dialog",lambda dialog: dialog.accept())
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices")
                    and r.request.method=="POST" and "cancel_device_registration_review" in (r.request.post_data or "")):
                collection_tab.click()
            expect(collection_tab).to_have_attribute("aria-selected","true")
            page.get_by_role("tab",name="장비 및 계정",exact=True).click()
            expect(edit).to_have_value(f"{original}, {candidate}\t{candidate}")
            expect(field).to_have_value("")
            expect(result).to_contain_text("연결 확인을 취소했습니다")
            expect(page.locator("#append-confirm-review")).to_be_hidden()
            shell.close.assert_called_once()
            assert requests==[(candidate,"fixture")] and profiles.list()==[saved]
            page.close()
            return
        scheduled=[]
        def start(profile, password, prepared):
            assert profile.host==candidate and password=="fixture-only" and prepared._session is shell
            scheduled.append(("start",profile.id))
            with devices.monitor._lock:
                devices.monitor._states[profile.id]=dict(_initial(profile), profile=profile,
                    running=True, status="조회 완료", connection="SSH 인증 성공")
            shell.close()
            result_future=Future()
            result_future.set_result("success")
            return result_future

        with (patch.object(devices.monitor,"inspect_registration", side_effect=AssertionError("unexpected recheck")),
              patch.object(devices.monitor,"start_reviewed", side_effect=start),
              page.expect_request(lambda r:r.url.endswith("/api/desktop/devices")
                                and "commit_device_registration" in (r.post_data or "")) as reply):
            with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices")
                                    and "commit_device_registration" in (r.request.post_data or "")) as saved_request:
                page.get_by_role("button",name="1대 목록에 저장").click(timeout=3000)
            assert saved_request.value.json().get("scheduled",0)==0
            expect(page.locator("#registration-overview")).to_be_visible()
            expect(page.locator("#test-results tr").filter(has_text=candidate)).to_contain_text("수집 시작 전")
        payload=reply.value.post_data_json
        assert "start_confirmed" not in payload
        assert not {"username","remember"}.intersection(payload)
        assert ("password" in payload) is missing_session
        expect(result).to_contain_text("1대 등록")
        expect(field).to_have_value("")
        kept,added=profiles.list()
        assert kept==saved and added.host==candidate
        assert profiles.registration_preview_input("192.0.2.52").account_revision==account
        assert devices.monitor.state(saved.id)["running"]
        assert not devices.monitor.state(added.id).get("running")
        assert not scheduled
        shell.close.assert_called_once()
        page.close()


if __name__ == "__main__":
    run(commit=False)
    run(commit=True)
    run(commit=True,transfer=True)
    run_existing()
    run_existing(missing_session=True)
    run_existing(missing_session=True, leave_review=True)
    print("Desktop registration review: first and existing roster, no writes before confirmation, edit revokes, safe session credential")
