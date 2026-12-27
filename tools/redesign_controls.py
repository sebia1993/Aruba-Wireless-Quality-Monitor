"""T-01 / T-05. Exercise both Desktop entry points without a device connection."""
from collections import deque
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from unittest.mock import patch

from tools.ui3_routes import open_settings_category
from playwright.sync_api import expect

from awqm.local_diagnostics import DesktopStorageUnavailable


def _scroll_check(page):
    overlaps = page.evaluate("""async () => {
        const root = document.fullscreenElement || document.scrollingElement;
        const heading = document.querySelector('.workspace-heading');
        const hits = [];
        for (const fraction of [0, .25, .5, .75, 1]) {
            root.scrollTop = (root.scrollHeight - root.clientHeight) * fraction;
            await new Promise(requestAnimationFrame);
            const box = heading.getBoundingClientRect();
            const targets = document.querySelectorAll(
                '#content .ui-kpi,#content .controller-card,#content .operator-noc-signal,#operator-collection-alert');
            for (const target of targets) {
                const r = target.getBoundingClientRect();
                if (r.height && r.bottom > 0 && r.top < innerHeight && box.bottom > r.top && box.top < r.bottom
                    && !heading.contains(target)) hits.push([fraction,target.className]);
            }
        }
        root.scrollTop = 0;
        return hits;
    }""")
    assert not overlaps, overlaps


def _verify_startup_handoff(browser, server):
    # Force the classic Desktop device script to apply its first real, valid
    # read before the diagnostic module can subscribe. Holding follow-up reads
    # proves the header uses that exact receipt rather than waiting for polling.
    with TemporaryDirectory() as tmp, server(Path(tmp)) as (base, token, devices):
        page = browser.new_page()
        delayed_module = []
        first = []
        followups = []

        def read_once(route):
            if not first:
                first.append(True)
                route.continue_()
            else:
                followups.append(route)

        page.route("**/diagnostic.js", lambda route: delayed_module.append(route))
        page.route("**/api/desktop/devices", read_once)
        try:
            with page.expect_response(lambda r: r.url.endswith("/api/desktop/devices")) as receipt:
                page.goto(base + "#settings=" + token, wait_until="commit")
            response = receipt.value
            assert response.status == 200 and response.json()["header_control"]["state"] == "no_devices"
            page.wait_for_function("() => snapshot?.slots?.length===0")
            assert page.evaluate("typeof window.awqmOperatorLocalCollection") == "undefined"
            assert len(delayed_module) == 1
            delayed_module.pop().continue_()
            button = page.locator("#header-collection-action")
            expect(button).to_have_text("장비 등록")
            button.click()
            expect(page.locator("#settings")).to_be_visible()
            assert not devices.monitor.requests
        finally:
            # End held interceptions explicitly before closing Playwright.
            page.unroute("**/api/desktop/devices", read_once)
            for route in delayed_module + followups:
                route.abort()
            page.close()


def _verify_start_failure(browser, server):
    """A start error survives successful status refreshes without retrying the action."""
    with TemporaryDirectory() as tmp, server(Path(tmp)) as (base, token, devices):
        devices.profiles.configure_shared("fixture", "fixture-only-password", False, ["192.0.2.1"])
        page = browser.new_page()
        page.set_default_timeout(8000)
        warning = page.locator("#operator-history-storage-warning")
        start = page.locator("#header-collection-action")
        receipt_panel=page.locator("#startup-recovery-panel")
        confirm = page.locator("#start-selected")
        def open_target_list():
            start.click()
            box = page.locator("#overview-start-options input:enabled")
            expect(box).to_have_count(1)
            box.check()
            expect(confirm).to_be_enabled()
        errors = []
        page.on("pageerror", lambda error: errors.append(error.name))
        locked = "진단 데이터베이스가 잠겨 있습니다. 잠시 후 다시 시도하세요."
        storage = {"suspended": False, "reason": None}
        try:
            devices._history_storage = lambda: dict(storage)
            page.goto(base + "#settings=" + token)
            expect(start).to_contain_text("정기 수집 시작")
            with patch.object(devices.monitor, "start", side_effect=DesktopStorageUnavailable(
                    "storage_locked", locked)) as attempts:
                held = []
                def delay_start(route):
                    if route.request.post_data_json.get("action") == "start_selected":
                        held.append(route)
                    else:
                        route.continue_()
                page.route("**/api/desktop/devices", delay_start)
                open_target_list()
                assert attempts.call_count == 0
                with page.expect_request(lambda r: r.url.endswith("/api/desktop/devices")
                                         and r.post_data_json.get("action") == "start_selected"):
                    confirm.click()
                try:
                    expect(confirm).to_be_disabled()
                    expect(page.locator("#device-control-result")).to_contain_text("시작 요청 중", timeout=1500)
                finally:
                    for route in held:
                        route.continue_()
                    page.unroute("**/api/desktop/devices", delay_start)
                expect(receipt_panel).to_contain_text("storage_locked")
                expect(receipt_panel).to_contain_text("진단 DB가 잠겨 있습니다")
                expect(start).to_be_enabled()
                expect(page.locator("#notice")).not_to_contain_text("storage_locked")
                page.evaluate("awqmRefreshDevices()")
                page.evaluate("awqmRefreshOverview()")
                expect(receipt_panel).to_be_visible()
                expect(receipt_panel).to_contain_text("storage_locked")
                assert attempts.call_count == 1

                # A different cause from the latest read must supersede stale text.
                storage.update(suspended=True, reason="write_unavailable", failure={
                    "reason": "database_integrity_failed",
                    "error": "진단 DB 무결성 검사에 실패했습니다. 기존 DB를 보존하세요."})
                page.evaluate("awqmRefreshDevices()")
                expect(warning).to_contain_text("database_integrity_failed")
                expect(warning).not_to_contain_text("storage_locked")
                page.reload()
                expect(warning).to_contain_text("기존 DB를 보존")
                page.locator("#nav [data-view=observations]").click()
                expect(page.locator("#observation-storage-warning")).to_contain_text("database_integrity_failed")
                expect(page.locator("#observation-storage-warning")).to_be_in_viewport()
                storage.clear()
                storage.update(suspended=False, reason=None)
                page.evaluate("awqmRefreshDevices()")
                expect(page.locator("#observation-storage-warning")).to_be_hidden()

                storage["warning"] = {"reason": "maintenance_state_invalid",
                                      "error": "자동 정리를 보류했습니다. 점검은 계속됩니다."}
                open_settings_category(page, "장비 관리")
                page.evaluate("awqmRefreshDevices()")
                expect(warning).to_contain_text("maintenance_state_invalid")
                expect(warning).not_to_contain_text("이력 저장 일시 중단")
                storage["warning"] = {"reason": "maintenance_state_unwritable",
                                      "error": "쓰기 권한과 여유 공간을 확인하세요."}
                page.evaluate("awqmRefreshDevices()")
                expect(warning).to_contain_text("maintenance_state_unwritable")
                expect(warning).not_to_contain_text("이력 저장 일시 중단")
                def request_and_confirm_failure():
                    page.locator("#settings-open-overview").click()
                    open_target_list()
                    prior=devices.startup.status()["startup"].get("id")
                    with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices")
                            and r.request.post_data_json.get("action")=="startup_status"
                            and r.json().get("startup",{}).get("id")!=prior):
                        confirm.click()
                    expect(receipt_panel).to_contain_text("storage_locked")
                    expect(start).to_be_enabled()
                request_and_confirm_failure()
                open_settings_category(page,"장비 및 계정")
                page.locator("#password").fill("fixture-only-password")
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator("#save").click()
                expect(page.locator("#password")).to_have_value("")
                assert attempts.call_count == 2
                request_and_confirm_failure()
                assert attempts.call_count == 3

                storage.pop("warning")
                devices.profiles.forget_session()
                page.reload()
                expect(start).to_contain_text("정기 수집 시작")
                open_target_list()
                confirm.click()
                page.locator("#selected-password").fill("fixture-only-password")
                prior=devices.startup.status()["startup"].get("id")
                page.locator("#start-selected-form button[type=submit]").click()
                with page.expect_response(lambda r:r.url.endswith("/api/desktop/devices") and r.request.post_data_json.get("action")=="startup_status" and r.json().get("startup",{}).get("id")!=prior):
                    pass
                expect(receipt_panel).to_contain_text("storage_locked")
                expect(receipt_panel).not_to_contain_text("fixture-only-password")
                expect(page.locator("#start-selected-credential")).to_be_hidden()
                assert attempts.call_count == 4
                assert not devices.monitor.requests
            open_target_list()
            confirm.click()
            expect(start).to_contain_text("정기 수집 중지")
            expect(warning).to_be_hidden()
            assert devices.monitor.requests == [("WLC-1", False)]

            def fail_read(route):
                if route.request.post_data_json.get("action") == "read":
                    route.fulfill(status=503, json={"reason": "profile_db_unavailable", "error": "PRIVATE_DETAILS"})
                else:
                    route.continue_()

            page.route("**/api/desktop/devices", fail_read)
            page.evaluate("awqmRefreshDevices()")
            expect(warning).to_contain_text("장비 상태 조회 실패")
            expect(warning).to_contain_text("profile_db_unavailable")
            expect(page.locator("body")).not_to_contain_text("PRIVATE_DETAILS")
            page.unroute("**/api/desktop/devices", fail_read)
            page.evaluate("awqmRefreshDevices()")
            expect(warning).to_be_hidden()
            expect(start).to_contain_text("정기 수집 중지")
            assert not errors, errors
        finally:
            page.close()


def _expect_header_start(page, button, devices):
    """Keep the existing 5s gate; emit bounded stage evidence only on failure."""
    t0 = monotonic()
    events = deque(maxlen=32)
    actions = {"start_selected", "startup_status", "read", "search"}

    def event(stage, status=None):
        events.append((round((monotonic() - t0) * 1000), stage, status))

    def action(request):
        if request.method == "POST" and request.url.endswith("/api/desktop/devices"):
            try:
                name = request.post_data_json.get("action")
                return name if name in actions else None
            except (AttributeError, ValueError):
                return None
        return None

    def request_seen(request):
        if name := action(request):
            event("request:" + name)

    def reply_seen(response):
        if name := action(response.request):
            event("headers:" + name, response.status)

    def request_done(request):
        if name := action(request):
            event("body:" + name)

    def request_failed(request):
        if name := action(request):
            event("failed:" + name)

    def timed(stack, owner, method):
        original = getattr(owner, method)
        def wrapped(*args, **kwargs):
            if method == "dispatch":
                name = args[0].get("action")
                if name not in actions:
                    return original(*args, **kwargs)
            else:
                name = method
            event("server-enter:" + name)
            try:
                return original(*args, **kwargs)
            finally:
                event("server-exit:" + name)
        stack.enter_context(patch.object(owner, method, new=wrapped))

    listeners = {"request": request_seen, "response": reply_seen,
                 "requestfinished": request_done, "requestfailed": request_failed}
    for name, callback in listeners.items():
        page.on(name, callback)
    try:
        with ExitStack() as stack:
            for method in ("dispatch", "_begin_sequence", "_record_desktop_audit"):
                timed(stack, devices, method)
            timed(stack, devices.monitor, "start")
            finished=Event()
            original_finish=devices._finish_sequence
            def finish(*args,**kwargs):
                event("server-enter:_finish_sequence")
                try:return original_finish(*args,**kwargs)
                finally:
                    event("server-exit:_finish_sequence");finished.set()
            stack.enter_context(patch.object(devices,"_finish_sequence",new=finish))
            event("activate")
            button.click()
            confirm = page.locator("#start-selected")
            expect(confirm).to_be_enabled()
            assert not devices.monitor.requests
            with page.expect_response(lambda response:action(response.request)=="start_selected") as started:
                confirm.evaluate("b=>{b.click();b.click();}")
            assert started.value.ok and started.value.json()["start_state"]=="starting"
            if not finished.wait(5):
                raise AssertionError("synthetic device batch did not finish within five seconds")
            with devices.lock:
                assert devices.batch is None
                counts={status:list(devices.checks.values()).count(status) for status in set(devices.checks.values())}
            assert counts=={"success":6,"failed":1},counts
            page.evaluate("awqmRefreshDevices()")
            expect(button).to_contain_text("정기 수집 중지", timeout=5000)
    except AssertionError:
        # Only enum/boolean/count/timings; never include request/response bodies
        # or arbitrary text from controls, error messages or profiles.
        try:
            label = button.text_content(timeout=400) or ""
            ui_state = next((name for prefix, name in (
                ("정기 수집 준비 중", "starting"), ("상태 확인 중", "loading"),
                ("▶ 정기 수집 시작", "start"), ("■ 정기 수집 중지", "stop"))
                if label.startswith(prefix)), "other")
            ui_disabled = button.is_disabled(timeout=400)
        except Exception:
            ui_state, ui_disabled = "unavailable", None
        print("header-start-stage-evidence " + json.dumps({
            "ui": ui_state, "disabled": ui_disabled,
            "synthetic_monitor_start_calls": len(devices.monitor.requests),
            "batch_present": devices.batch is not None, "events": list(events),
        }), flush=True)
        raise
    finally:
        for name, callback in listeners.items():
            page.remove_listener(name, callback)


def verify(browser, server):
    _verify_startup_handoff(browser, server)
    _verify_start_failure(browser, server)
    profile = dict(action="configure", username="fixture", password="fixture-only-password",
                   remember=False, hosts=[f"192.0.2.{n}" for n in range(1, 8)])
    with TemporaryDirectory() as tmp, server(Path(tmp)) as (base, token, devices):
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            page.set_default_timeout(6500)
            page.goto(base + "#settings=" + token)
            button = page.locator("#header-collection-action")
            expect(button).to_have_text("장비 등록")
            button.click()
            expect(page.locator("#settings")).to_be_visible()
            devices.dispatch(profile)
            devices.monitor.provision_existing_trust(profile["hosts"])
            page.reload()
            page.locator("#nav [data-view=overview]").click()
            expect(button).to_contain_text("정기 수집 시작")
            page.evaluate("awqmOperatorLocalCollection(null)")
            expect(button).to_be_disabled()
            expect(button).to_have_text("상태 확인 중")
            page.evaluate("awqmRefreshDevices()")
            _expect_header_start(page, button, devices)
            expect(page.locator("#test-results tr[data-test-status=success]")).to_have_count(6)
            assert devices.monitor.requests == [(f"WLC-{n}", False) for n in range(1, 8)]
            page.goto(base + "devices#settings=" + token)
            page.locator("#nav [data-view=overview]").click()
            expect(page.locator(".controller-card")).to_have_count(7)
            expect(page.locator("#cards")).to_be_empty()
            button.click()
            pop = page.locator("#header-stop-confirm-popover")
            expect(pop).to_be_visible()
            # Keyboard activation also has to remove an open popover in NOC.
            page.locator("#noc-mode").evaluate("b=>b.click()")
            expect(pop).to_have_count(0)
            expect(button).to_have_count(0)
            page.keyboard.press("Escape")
            expect(button).to_contain_text("정기 수집 중지")
            def stop_response(response, action, slot=None):
                request = response.request
                if request.method != "POST" or not request.url.endswith("/api/desktop/devices"):
                    return False
                fields = request.post_data_json
                return fields.get("action") == action and (slot is None or fields.get("id") == slot)

            button.click()
            with page.expect_response(lambda r: stop_response(r, "header_stop_one", "WLC-2")) as individual:
                pop.get_by_role("button", name="WLC-2 정기 수집 중지", exact=True).click()
            assert individual.value.ok and individual.value.json().get("ok") is True
            # A passive refresh can close the popover before its action finishes.
            # Wait for the real success notice emitted after the action's refresh.
            expect(page.locator("#notice")).to_contain_text("WLC-2 정기 수집을 중지했습니다.")
            expect(pop).to_have_count(0)
            assert not devices.monitor.state("WLC-2")["running"] and devices.monitor.state("WLC-1")["running"]
            button.click()
            with page.expect_response(lambda r: stop_response(r, "stop_all")) as entire:
                page.locator("#header-stop-all-confirm").click()
            assert entire.value.ok and entire.value.json().get("stopped") is True
            expect(button).to_contain_text("정기 수집 시작")
            assert not any(devices.monitor.state(f"WLC-{n}")["running"] for n in range(1,8))
            old_revision = devices.observation_scope_revision
            devices.dispatch(profile | {"hosts": [f"192.0.2.{n}" for n in range(10, 17)]})
            try:
                devices.dispatch({"action": "header_start", "header_revision": old_revision})
            except ValueError:
                pass
            else:
                raise AssertionError("old scope accepted after a same-size replacement")
            assert len(devices.monitor.requests) == 7
            assert not errors, errors
        finally:
            page.close()

        for width in (360, 768, 1280):
            for scale in (1, 1.5):
                page = browser.new_page(viewport={"width": width, "height": 580}, device_scale_factor=scale)
                try:
                    page.goto(base + "#settings=" + token)
                    expect(page.locator(".controller-card")).to_have_count(7)
                    _scroll_check(page)
                    page.locator("#noc-mode").click()
                    expect(page.locator(".operator-noc-signal")).to_be_visible()
                    _scroll_check(page)
                    page.locator("#noc-detail-mode").click()
                    expect(page.locator("#content .ui-kpi")).to_have_count(5)
                    _scroll_check(page)
                    page.locator("#noc-mode").click()
                    expect(page.locator("#header-collection-action")).to_be_visible()
                finally:
                    page.close()
        assert len(devices.monitor.requests) == 7
