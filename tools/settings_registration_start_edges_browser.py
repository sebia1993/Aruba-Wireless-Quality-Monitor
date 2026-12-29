"""S05: exact first-registration edge cases with loopback and synthetic handles."""
from concurrent.futures import Future
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, time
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

    def start(watch, profile, password, *, probe, startup, **_):
        assert handles[profile.host].close.call_count == 1 and not probe
        assert startup.registration_proofs[profile.id]==("wlc",PIN)
        future=Future()
        if case == "one-start-failed" and profile.host == HOSTS[1]:
            future.set_result("failed")
            return future
        started.append(profile.host)
        with watch._lock:
            watch._states[profile.id]=dict(_initial(profile),profile=profile,running=True,
                                           status="조회 완료",connection="SSH 인증 성공")

        future.set_result("success")
        return future

    rechecked=[]
    def inspect_one(watch, profile, password):
        assert profile.host=={"none":HOSTS[1],"first-refused":HOSTS[0]}[case] and password=="fixture-only"
        rechecked.append(profile.id)
        with devices.profiles._database() as db:
            db.execute("INSERT INTO ssh_host_keys(host,port,fingerprint) VALUES (?,22,?)", (profile.host,PIN))
        with watch._lock:
            watch._states[profile.id]=dict(_initial(profile), profile=profile, running=False,
                registration_authenticated=True, registration_fingerprint=PIN,
                role_check={"observed":"wlc","reason":"verified"})
        future=Future()
        future.set_result("success")
        return future

    with (TemporaryDirectory() as temp,
          server(Path(temp), monitor_factory=lambda _: DeviceMonitor(session_factory=forbid)) as
          (base,token,devices), pw.chromium.launch(
              executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser,
          patch("awqm.device_web.inspect_unregistered_connection",side_effect=inspect),
          patch.object(DeviceMonitor,"inspect_registration",inspect_one),
          patch.object(DeviceMonitor,"start",start)):
        page=browser.new_page()
        page.goto(base+"#settings="+token)
        verify(page)
        page.locator("#hosts").fill("\n".join(HOSTS))
        page.locator("#wizard-next").click()
        page.locator("#username").fill("fixture")
        page.locator("#password").fill("fixture-only")
        page.get_by_role("button",name="연결 한 번 확인",exact=True).click()
        summary=page.locator("#wizard-review-summary")
        expect(summary).to_contain_text("연결 확인 완료")
        review=page.locator("#wizard-review-rows")
        if case == "first-refused":
            expect(review.locator("li").first).to_contain_text("로그인 거부")
            expect(review.get_by_text("아직 연결을 확인하지 않음")).to_have_count(2)
            expect(summary).to_contain_text("앞 장비의 계정 문제를 해결한 뒤 다시 확인하세요.")
        begin=page.locator("#wizard-start")
        healthy=case in ("all","one-start-failed")
        if healthy:
            expect(summary).to_contain_text("연결 확인 완료 3대 · 확인 필요 0대")
            expect(begin).to_have_text("3대 목록에 저장")
        else:
            expect(summary).to_contain_text("확인 필요 3대")
            expect(begin).to_have_text("3대 목록에 저장")
        begin.click()
        expect(page.locator("#notice")).to_contain_text("장비 3대를 등록했습니다")
        rows=page.locator("#test-results tr[data-id]")
        expect(rows).to_have_count(3)
        assert not started
        expect(page.locator("#test-summary")).to_contain_text("수집 중 0대")
        if healthy:
            page.locator("#registration-overview").click()
        else:
            expect(page.locator("#registration-overview")).to_be_hidden()
            expect(page.locator("#registration-counts")).to_contain_text("수집 시작 가능 0대")
            page.locator("#settings-device-overview").click()
        boxes=page.locator("#overview-start-options input:enabled")
        expect(boxes).to_have_count(3 if healthy else 0)
        expect(page.locator("#start-selected")).to_be_disabled()
        if healthy:
            for box in boxes.all():
                box.check()
            with page.expect_request(lambda r:r.url.endswith("/api/desktop/devices") and
                                     r.post_data_json.get("action")=="start_selected") as request:
                page.locator("#start-selected").click()
            assert request.value.post_data_json["ids"]==[p.id for p in devices.profiles.list()]
            expect(page.locator("#test-summary")).to_contain_text(
                "수집 중 3대" if case=="all" else "수집 중 2대",timeout=15000)
        if case=="one-start-failed":
            expect(page.locator("#test-summary")).to_contain_text("확인 필요 1대")
            expect(rows.first).to_contain_text(HOSTS[1])
            expect(rows.first).to_contain_text("수집 시작 실패")
            expect(page.locator("#test-results [data-registration-review=needs-confirmation]")).to_have_count(1)
            page.reload()
            expect(rows.first).to_contain_text("수집 시작 실패")
        elif case=="all":
            expect(page.locator("#test-summary")).to_contain_text("확인 필요 0대")
        else:
            expect(page.locator("#test-summary")).to_contain_text("확인 필요 3대")
        if case in ("none","first-refused"):
            # Rechecking a rejected account is explicit and does not log in to
            # devices that were held back by the original refusal.
            target=devices.profiles.list()[0 if case=="first-refused" else 1]
            if case=="none":
                page.locator("#collection-slot").select_option(target.id)
            page.locator("#open-device-account").click()
            if case=="first-refused":
                page.locator("#registration-account").click()
                expect(page.locator("#registration-breakdown")).to_contain_text("로그인 거부 1대 · 미시도 2대")
                assert devices.monitor.login_blocked and not rechecked
            expect(page.locator("#slot")).to_have_value(target.id)
            page.locator("#device-attention-only").click()
            with page.expect_request(lambda r:r.url.endswith("/api/desktop/devices") and
                                     r.post_data_json.get("action")=="verify_device_batch") as recheck:
                page.locator("#recheck-device").click()
            assert recheck.value.post_data_json["ids"]==[target.id]
            expect(page.locator("#test-summary")).to_contain_text("연결 확인 완료 1대 · 확인 필요 2대 · 수집 중 0대")
            expect(rows).to_have_count(2)
            expect(page.locator("#recheck-device")).to_be_hidden()
            assert rechecked==[target.id]
            if case=="first-refused":
                expect(page.locator("#registration-account")).to_be_hidden()
                assert not devices.monitor.login_blocked
                assert [row["state"] for row in devices.profiles.device_batch_reviews().values()].count("not_attempted")==2
        assert len(devices.profiles.list()) == 3
        assert tuple(seen) == (HOSTS[:1] if case == "first-refused" else HOSTS)
        assert tuple(started) == {"all":HOSTS,"one-start-failed":(HOSTS[0],HOSTS[2])}.get(case,())
        for handle in handles.values():
            handle.close.assert_called_once_with()
        print("S05:",case,"passed",flush=True)


def verify_target_roster(pw):
    """The tray route selects nothing new, even after a pause and password loss."""
    with (TemporaryDirectory() as tmp, server(Path(tmp)) as (base, token, web),
          pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
        hosts = [f"192.0.2.{n}" for n in range(1, 23)]
        web.profiles.configure_shared("fixture", "fixture-only-password", False, hosts)
        web.monitor.provision_existing_trust(hosts)
        page = browser.new_page(viewport={"width":390, "height":810})
        page.set_default_timeout(6500)
        route = base + "#settings=" + token + "&collection=targets&awqm_window=0123456789ab"
        page.goto(route)
        expect(page.locator("#collection-target-title")).to_be_focused()
        checks = page.locator("#overview-start-options input:checked")
        expect(checks).to_have_count(22)
        button = page.locator("#start-selected")
        expect(button).to_be_enabled()
        expect(button).to_have_text("선택한 22대 수집 시작")
        checks.last.uncheck()
        expect(button).to_be_disabled()
        expect(page.locator("#overview-start-count")).to_contain_text("한 번에 20대")
        checks.last.uncheck()
        expect(button).to_be_enabled()
        expect(button).to_have_text("선택한 20대 수집 시작")
        assert not web.monitor.requests
        assert page.locator("#overview-device-control").evaluate("n=>n.scrollWidth<=n.clientWidth+1")
        page.locator("#start-clear").click()
        expect(button).to_be_disabled()
        for ident in ("WLC-1", "WLC-3"):
            page.locator(f'#overview-start-options input[value="{ident}"]').check()
        assert not web.monitor.requests
        button.click()
        expect(page.locator("#startup-recovery-panel")).to_contain_text("첫 수집 완료 2/2대")
        page.close()
        assert all(web.monitor.state(i)["running"] for i in ("WLC-1", "WLC-3"))
        web.dispatch({"action":"pause_wlc", "id":"WLC-2"})
        web.toggle_collection_pause(expected=web.tray_snapshot())
        web.profiles.append_shared_devices(["192.0.2.99"])
        web.profiles.forget_session()
        page = browser.new_page()
        page.set_default_timeout(6500)
        page.goto(route)
        expect(page.locator("#collection-target-title")).to_be_focused()
        expect(page.locator("#overview-start-options input:checked")).to_have_count(0)
        expect(page.locator("#overview-start-options input:enabled")).to_have_count(2)
        expect(page.locator('#overview-start-options input[value="WLC-23"]')).to_be_disabled()
        page.locator("#collection-slot").select_option("WLC-2")
        expect(page.locator("#pause-wlc")).to_be_disabled()
        page.locator('#overview-start-options input[value="WLC-3"]').check()
        page.locator("#start-selected").click()
        page.locator("#selected-password").fill("fixture-only-password")
        assert web.monitor.requests == [("WLC-1", False), ("WLC-3", False)]
        with page.expect_request(lambda req:req.url.endswith("/api/desktop/devices") and
                                 req.post_data_json.get("action")=="start_selected") as submission:
            page.locator("#start-selected-form button[type=submit]").click()
        resume = submission.value.post_data_json
        assert resume["mode"] == "resume" and resume["ids"] == ["WLC-3"]
        assert resume["request_id"] and resume["selection_token"]
        expect(page.locator("#startup-recovery-panel")).to_contain_text("첫 수집 완료 1/1대")
        assert web.monitor.requests == [("WLC-1", False), ("WLC-3", False), ("WLC-3", False)]
        expect(page.locator("#operator-collection-status")).to_have_text("1대 수집 중 · 2대 일시정지")
        assert web.tray_snapshot().paused_ids == ("WLC-1",)
        page.locator("#header-collection-action").click()
        rows=page.locator("#header-stop-confirm-popover")
        expect(rows.locator('[data-controller="WLC-23"] button')).to_have_count(0)
        expect(rows.locator('[data-controller="WLC-3"]').get_by_role("button",name="일시정지",exact=True)).to_be_enabled()
        rows.locator('[data-controller="WLC-1"]').get_by_role("button",name="재개 대상 선택").click()
        expect(page.locator("#overview-start-options input:enabled")).to_have_count(1)
        page.locator('#overview-start-options input[value="WLC-1"]').check()
        page.locator("#start-selected").click()
        expect(page.locator("#operator-collection-status")).to_have_text("2대 수집 중 · 1대 일시정지")
        assert web.monitor.requests == [("WLC-1", False), ("WLC-3", False), ("WLC-3", False), ("WLC-1", False)]
        assert not web.tray_snapshot().paused_ids
        page.close()
    print("Roster PASS: unchanged 22, changed 21 blocked, 20 allowed, explicit two, tray resume one", flush=True)


def verify_cluster_controls(pw):
    """Two groups share one desktop, but a scoped action must never expand to the fleet."""
    groups = [{"group":key, "members":2, "member_slots":slots, "last_at":int(time())}
              for key,slots in (("east",["WLC-1","WLC-2"]), ("west",["WLC-3","WLC-4"]))]
    with (TemporaryDirectory() as tmp, server(Path(tmp)) as (base, token, web),
          patch("awqm.rf_store.RFStore.current_rosters",return_value=groups),
          pw.chromium.launch(executable_path=os.environ.get("AWQM_TEST_CHROMIUM")) as browser):
        hosts = [f"192.0.2.{n}" for n in range(1,5)]
        web.profiles.configure_shared("fixture", "fixture-only-password", False, hosts)
        web.monitor.provision_existing_trust(hosts)
        page = browser.new_page()
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.goto(base+"#settings="+token)
        scope=page.locator("#global-cluster-scope")
        scope.select_option("rf:west")
        options=page.locator("#overview-start-options input")
        expect(options).to_have_count(2)
        expect(page.locator("#collection-slot option")).to_have_count(2)
        assert options.evaluate_all("rows=>rows.map(row=>row.value)")==["WLC-3","WLC-4"]
        expect(page.locator("#collection-slot")).to_have_value("WLC-3")
        with page.expect_request(lambda req:req.url.endswith("/api/desktop/devices") and
                                 req.post_data_json.get("action")=="start_selected") as submission:
            page.locator("#start-selected").click()
        data=submission.value.post_data_json
        assert data["ids"]==["WLC-3","WLC-4"] and data["collection_scope"]["primary"]=="rf:west"
        expect(page.locator("#startup-recovery-panel")).to_contain_text("첫 수집 완료 2/2대")
        assert web.monitor.requests==[("WLC-3",False),("WLC-4",False)]
        page.locator("#header-collection-action").click()
        dialog=page.locator("#header-stop-confirm-popover")
        expect(dialog.locator("[data-controller]")).to_have_count(2)
        expect(dialog.locator("#header-stop-all-confirm")).to_have_count(0)
        page.keyboard.press("Escape")
        scope.select_option("rf:east")
        expect(page.locator("#collection-slot")).to_have_value("WLC-1")
        expect(page.locator("#startup-recovery-panel")).to_be_hidden()
        expect(page.locator("#header-collection-action")).to_have_text("수집 대상 선택")
        expect(page.locator("#overview-start-options input:checked")).to_have_count(2)
        scope.select_option("all")
        expect(page.locator("#overview-start-options input:checked")).to_have_count(0)
        page.locator("#header-collection-action").click()
        expect(dialog.locator("#header-stop-all-confirm")).to_be_visible()
        expect(dialog.locator('[data-controller="WLC-1"] button')).to_have_count(0)
        dialog.locator("#header-stop-all-confirm").click()
        expect(page.locator("#header-collection-action")).to_have_text("수집 대상 선택")
        assert not web.monitored and not errors,errors
        groups.pop()
        web.profiles.configure_shared("fixture", "fixture-only-password", False, hosts[:2])
        page.reload()
        expect(scope).to_have_value("rf:east")
        page.locator("#clear-global-wlc").click()
        expect(scope).to_have_value("all")
        expect(options).to_have_count(2)
        assert not errors,errors
        page.close()
    print("Cluster targets, hidden controls, fleet stop and single-cluster summary PASS",flush=True)


def run():
    with sync_playwright() as playwright:
        verify_cluster_controls(playwright)
        verify_target_roster(playwright)
        for mode in ("none","first-refused","all","one-start-failed"):
            scenario(playwright,mode)


if __name__ == "__main__":
    run()
